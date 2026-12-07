"""
engine.py -- the loop: poll -> classify -> evaluate -> trade or observe ->
manage exits -> enforce risk limits.

Three kinds of trade are journaled:
  live      sent to Alpaca (paper unless config says live)
  shadow    an OBSERVE signal, priced but never sent; this is how rules earn
            (or fail to earn) promotion
  filtered  a signal the filters blocked, priced anyway, so you can check
            whether the filters actually help
"""

import logging
import threading
from datetime import datetime, timezone
from typing import Dict, Optional

from .broker import Broker, get_groq_key
from .classify import classify
from .config import Config, CONFIG, TRADE, OBSERVE
from .feeds import FeedHub
from .journal import Journal
from .signals import evaluate, fade_signal

log = logging.getLogger("p2c")


class Engine:
    def __init__(self, cfg: Config = CONFIG, journal: Optional[Journal] = None,
                 broker: Optional[Broker] = None):
        self.cfg = cfg
        self.journal = journal or Journal()
        self.broker = broker or Broker(cfg)
        self.hub = FeedHub(cfg)
        self.groq_key: Optional[str] = None
        self.running = False
        self.halted = False
        self.halt_reason = ""
        self.warm = False
        self.last_poll: Optional[str] = None
        self.errors = []
        self.high_water: Optional[float] = None
        self.day_start_equity: Optional[float] = None
        self.day: Optional[str] = None
        self.last_fade_day: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    # ---------------------------------------------------------------- control
    def start(self):
        if self.running:
            return
        self._stop.clear()
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.running = False

    def _err(self, msg: str):
        log.warning(msg)
        self.errors = ([f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {msg}"]
                       + self.errors)[:25]

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.step()
            except Exception as e:
                self._err(f"step failed: {e}")
            self._stop.wait(self.cfg.sources.poll_seconds)

    # ---------------------------------------------------------------- one cycle
    def step(self):
        self.last_poll = datetime.now(timezone.utc).isoformat()
        posts = self.hub.poll()
        if not self.warm:
            # First poll: everything already in the feeds is history. Record it,
            # never trade it.
            for p in posts:
                if not self.journal.seen(p.id):
                    self.journal.add_post(p, None, warm_start=True)
            self.warm = True
            return
        self._risk_check()
        self._maybe_fade()
        for p in posts:
            if self.journal.seen(p.id):
                continue
            self._handle_post(p)
        self._manage_exits()

    def _groq(self):
        return self.groq_key or get_groq_key()

    def _handle_post(self, post):
        cls = classify(post.text, self._groq(), self.cfg)
        if cls.error:
            self._err(cls.error[:160])
        self.journal.add_post(post, cls)
        if not (cls.companies or cls.themes):
            return
        cache: Dict[str, object] = {}

        def ctx(sym):
            if sym not in cache:
                try:
                    cache[sym] = self.broker.context(sym, post.created_at)
                except Exception as e:
                    self._err(f"market data {sym}: {e}")
                    cache[sym] = None
            return cache[sym]

        for sig in evaluate(post, cls, ctx, self.cfg):
            self.journal.add_signal(sig)
            c = cache.get(sig.symbol)
            price = getattr(c, "price_now", None) if c else None
            if not sig.actionable:
                if price and c.market_open:
                    self.journal.open_trade("filtered", sig.rule, post.id, sig.symbol,
                                            sig.side, 0, price)
                continue
            if sig.mode == TRADE and not self.halted:
                self._place(sig, price)
            elif sig.mode in (TRADE, OBSERVE) and price:
                self.journal.open_trade("shadow", sig.rule, post.id, sig.symbol, sig.side,
                                        0, price)

    def _place(self, sig, price):
        r = self.cfg.risk
        if not price:
            self._err(f"no price for {sig.symbol}; not trading")
            return
        open_live = self.journal.open_trades("live")
        if len(open_live) >= r.max_concurrent_positions:
            self._err(f"max concurrent positions reached; {sig.symbol} shadowed instead")
            self.journal.open_trade("shadow", sig.rule, sig.post_id, sig.symbol, sig.side, 0, price)
            return
        if self.journal.trades_today("live") >= r.max_new_trades_per_day:
            self._err(f"daily trade cap reached; {sig.symbol} shadowed instead")
            self.journal.open_trade("shadow", sig.rule, sig.post_id, sig.symbol, sig.side, 0, price)
            return
        if any(t["symbol"] == sig.symbol for t in open_live):
            return
        try:
            notional = r.max_position_pct * self.broker.equity()
            order, qty = self.broker.submit_bracket(sig.symbol, sig.side, notional, price)
            self.journal.open_trade("live", sig.rule, sig.post_id, sig.symbol, sig.side, qty,
                                    price, order_id=str(order.id))
            log.warning("ORDER %s %s x%s (%s)", sig.side, sig.symbol, qty, sig.rule)
        except Exception as e:
            self._err(f"order {sig.symbol} failed: {e}")

    # ---------------------------------------------------------------- exits
    def _manage_exits(self):
        try:
            clk = self.broker.clock()
        except Exception as e:
            self._err(f"clock: {e}")
            return
        now = datetime.now(timezone.utc)
        mins_to_close = (clk.next_close - now).total_seconds() / 60.0 if clk.is_open else 0
        closing_time = clk.is_open and mins_to_close <= self.cfg.signal.exit_minutes_before_close
        rt = self.cfg.cost.round_trip_bps()
        rk = self.cfg.risk

        for t in self.journal.open_trades("live"):
            status, fill, exit_px = self.broker.order_status(t["order_id"])
            if exit_px:
                self.journal.close_trade(t["rowid"], exit_px, "bracket", rt)
                continue
            if status and status.split(".")[-1].lower() in ("canceled", "expired", "rejected"):
                self.journal.close_trade(t["rowid"], None, f"entry {status}", rt)
                continue
            stale = clk.is_open and t["entry_ts"][:10] != now.date().isoformat()
            if closing_time or stale:
                try:
                    self.broker.close_app_position(t["order_id"], t["symbol"], t["side"], t["qty"])
                    self.journal.close_trade(t["rowid"], self.broker.latest_price(t["symbol"]),
                                             "time exit", rt)
                except Exception as e:
                    self._err(f"time exit {t['symbol']}: {e}")

        for kind in ("shadow", "filtered"):
            for t in self.journal.open_trades(kind):
                px = self.broker.latest_price(t["symbol"]) if clk.is_open else None
                if px and t["entry_price"]:
                    d = 1 if t["side"] == "buy" else -1
                    move = d * 100 * (px - t["entry_price"]) / t["entry_price"]
                    if move <= -rk.stop_loss_pct:
                        self.journal.close_trade(t["rowid"], px, "stop (simulated)", rt)
                        continue
                    if move >= rk.take_profit_pct:
                        self.journal.close_trade(t["rowid"], px, "target (simulated)", rt)
                        continue
                if closing_time:
                    self.journal.close_trade(t["rowid"], px, "time exit (simulated)", rt)
                elif not clk.is_open:
                    # Opened outside hours or missed the window: close at the
                    # last price we can get so the record is not left hanging.
                    self.journal.close_trade(t["rowid"], self.broker.latest_price(t["symbol"]),
                                             "market closed (simulated)", rt)

    # ---------------------------------------------------------------- fade
    def _maybe_fade(self):
        """Once per session, shortly after the open, create fade shadow trades
        against yesterday's large post-driven moves."""
        try:
            clk = self.broker.clock()
        except Exception:
            return
        if not clk.is_open:
            return
        today = datetime.now(timezone.utc).date().isoformat()
        if self.last_fade_day == today:
            return
        if self.broker.minutes_since_open(datetime.now(timezone.utc)) < \
                self.cfg.signal.skip_first_minutes:
            return
        self.last_fade_day = today
        for t in self.journal.trades(400):
            if t["status"] != "closed" or not t["exit_ts"] or t["exit_ts"].startswith(today):
                continue
            if t["rule"] not in ("company_negative", "company_positive"):
                continue
            if t["kind"] not in ("live", "shadow") or t["gross_ret_pct"] is None:
                continue
            if (datetime.now(timezone.utc) - datetime.fromisoformat(t["exit_ts"])).days > 3:
                continue
            try:
                c = self.broker.context(t["symbol"], datetime.now(timezone.utc))
            except Exception:
                c = None
            sig = fade_signal(t["rule"], t["symbol"], t["side"], t["gross_ret_pct"],
                              t["post_id"], c, self.cfg)
            if sig is None:
                continue
            self.journal.add_signal(sig)
            if sig.actionable and c and c.price_now:
                if sig.mode == TRADE and not self.halted:
                    self._place(sig, c.price_now)
                else:
                    self.journal.open_trade("shadow", "fade", t["post_id"], t["symbol"],
                                            sig.side, 0, c.price_now)

    # ---------------------------------------------------------------- risk
    def _risk_check(self):
        if self.halted:
            return
        try:
            eq = self.broker.equity()
        except Exception as e:
            self._err(f"equity: {e}")
            return
        today = datetime.now(timezone.utc).date().isoformat()
        if self.day != today:
            self.day, self.day_start_equity = today, eq
        self.high_water = max(self.high_water or eq, eq)
        dd = 100 * (self.high_water - eq) / self.high_water
        day_loss = 100 * (self.day_start_equity - eq) / self.day_start_equity
        r = self.cfg.risk
        if dd >= r.max_drawdown_halt_pct:
            self.halt(f"drawdown {dd:.1f}% from high-water")
        elif day_loss >= r.daily_loss_halt_pct:
            self.halt(f"daily loss {day_loss:.1f}%")

    def halt(self, reason: str):
        self.halted = True
        self.halt_reason = reason
        self._err(f"HALTED: {reason}. Flattening app positions.")
        self.flatten()

    def flatten(self):
        rt = self.cfg.cost.round_trip_bps()
        for t in self.journal.open_trades("live"):
            try:
                self.broker.close_app_position(t["order_id"], t["symbol"], t["side"], t["qty"])
                self.journal.close_trade(t["rowid"], self.broker.latest_price(t["symbol"]),
                                         "flatten", rt)
            except Exception as e:
                self._err(f"flatten {t['symbol']}: {e}")

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        return {
            "running": self.running, "halted": self.halted, "halt_reason": self.halt_reason,
            "mode": "LIVE (REAL MONEY)" if self.cfg.account.live else "PAPER",
            "last_poll": self.last_poll, "feed_health": self.hub.health,
            "errors": self.errors, "groq": bool(self._groq()),
            "rules": vars(self.cfg.rules),
        }
