"""
eventstudy.py -- test the rules on past posts before trusting them.

    python run.py backtest --posts my_posts.json
    python run.py backtest --from-journal

For every past post it rebuilds what the live app would have known (price at
the post, price 30 minutes before, price after a realistic detection delay),
runs the SAME evaluate() used live, and simulates each surviving signal with
1-minute bars: entry one bar after detection, exit at the stop, the target or
5 minutes before the close. Returns are reported raw, net of the cost model,
and market-adjusted against SPY over the same minutes (the market-adjusted
model, MacKinlay 1997).

Outputs data/backtest_events.csv and a per-rule table with t-stats and the
Deflated Sharpe Ratio. Needs Alpaca keys (free market data).
"""

import csv
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone, time as dtime
from typing import Dict, List, Optional

from .classify import classify
from .config import Config, CONFIG
from .journal import HERE
from .models import MarketContext, Post
from .signals import evaluate
from .stats import rule_report
from . import tickers

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:   # pragma: no cover
    ET = None

DATA = os.path.join(HERE, "data")
CACHE = os.path.join(DATA, "classify_cache.json")


# ----------------------------------------------------------------------------
def load_posts(path: str) -> List[Post]:
    """JSON list or CSV with a time field (created_at/date/timestamp) and a text
    field (text/content). Times without a zone are treated as UTC."""
    rows: List[dict]
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    else:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
            if isinstance(rows, dict):
                rows = rows.get("posts") or rows.get("data") or []
    out = []
    for i, r in enumerate(rows):
        t = r.get("created_at") or r.get("date") or r.get("timestamp") or r.get("createdAt")
        text = r.get("text") or r.get("content") or ""
        if not t or not text:
            continue
        try:
            dt = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        from .feeds import strip_html
        out.append(Post(id=str(r.get("id", i)), author=r.get("author", "realDonaldTrump"),
                        source="history", text=strip_html(text), created_at=dt,
                        detected_at=dt, url=r.get("url", "")))
    return out


def posts_from_journal(journal) -> List[Post]:
    import sqlite3
    out = []
    with sqlite3.connect(journal.path) as c:
        for r in c.execute("SELECT id, author, text, url, created_at FROM posts"):
            dt = datetime.fromisoformat(r[4])
            out.append(Post(id=r[0], author=r[1], source="history", text=r[2],
                            created_at=dt, detected_at=dt, url=r[3] or ""))
    return out


THEME_HINTS = ["war", "strike", "ceasefire", "peace", "tariff", "drill", "oil", "pipeline",
               "bitcoin", "crypto", "energy"]


def candidate(post: Post) -> bool:
    """Cheap prefilter so we only pay to classify posts that could matter."""
    low = post.text.lower()
    return bool(tickers.find_companies(post.text)) or any(h in low for h in THEME_HINTS)


# ----------------------------------------------------------------------------
class Bars:
    """1-minute and daily bars from Alpaca, cached per (symbol, day)."""

    def __init__(self, broker):
        self.broker = broker
        self._m: Dict[tuple, list] = {}
        self._adv: Dict[tuple, Optional[float]] = {}

    def minute(self, symbol: str, day) -> list:
        k = (symbol, day)
        if k not in self._m:
            from alpaca.data.requests import StockBarsRequest
            from alpaca.data.timeframe import TimeFrame
            from alpaca.data.enums import DataFeed
            start = datetime.combine(day, dtime(4, 0), ET).astimezone(timezone.utc)
            end = datetime.combine(day, dtime(20, 0), ET).astimezone(timezone.utc)
            try:
                bs = self.broker.data().get_stock_bars(StockBarsRequest(
                    symbol_or_symbols=symbol, timeframe=TimeFrame.Minute,
                    start=start, end=end, feed=DataFeed.IEX))
                self._m[k] = bs.data.get(symbol, [])
            except Exception:
                self._m[k] = []
        return self._m[k]

    def adv(self, symbol: str, day) -> Optional[float]:
        k = (symbol, day)
        if k not in self._adv:
            from alpaca.data.requests import StockBarsRequest
            from alpaca.data.timeframe import TimeFrame
            from alpaca.data.enums import DataFeed
            try:
                end = datetime.combine(day, dtime(0, 0), ET).astimezone(timezone.utc)
                bs = self.broker.data().get_stock_bars(StockBarsRequest(
                    symbol_or_symbols=symbol, timeframe=TimeFrame.Day,
                    start=end - timedelta(days=40), end=end, feed=DataFeed.IEX))
                rows = bs.data.get(symbol, [])[-20:]
                self._adv[k] = 20.0 * sum(float(b.close) * float(b.volume) for b in rows) \
                    / max(1, len(rows))
            except Exception:
                self._adv[k] = None
        return self._adv[k]


def _close_at(bars, when) -> Optional[float]:
    px = None
    for b in bars:
        if b.timestamp <= when:
            px = float(b.close)
        else:
            break
    return px


def _session(day):
    op = datetime.combine(day, dtime(9, 30), ET)
    cl = datetime.combine(day, dtime(16, 0), ET)
    return op.astimezone(timezone.utc), cl.astimezone(timezone.utc)


def historical_context(bars: Bars, symbol: str, post: Post, delay_s: int,
                       cfg: Config) -> Optional[MarketContext]:
    seen = post.created_at + timedelta(seconds=delay_s)
    day = seen.astimezone(ET).date()
    op, cl = _session(day)
    is_open = op <= seen < cl and day.weekday() < 5
    m = bars.minute(symbol, day)
    if not m:
        return None
    return MarketContext(
        market_open=is_open,
        minutes_since_open=(seen - op).total_seconds() / 60.0,
        minutes_to_close=(cl - seen).total_seconds() / 60.0,
        price_now=_close_at(m, seen),
        price_at_post=_close_at(m, post.created_at),
        price_before_post=_close_at(m, post.created_at - timedelta(
            minutes=cfg.signal.pre_post_window_minutes)),
        avg_dollar_volume=bars.adv(symbol, day),
    )


def simulate(bars: Bars, symbol: str, side: str, seen: datetime, cfg: Config):
    """Enter at the open of the first full minute after `seen`; exit at stop,
    target or the time exit. Returns (entry, exit, reason, exit_time)."""
    day = seen.astimezone(ET).date()
    _, cl = _session(day)
    t_exit = cl - timedelta(minutes=cfg.signal.exit_minutes_before_close)
    m = [b for b in bars.minute(symbol, day) if b.timestamp > seen and b.timestamp <= t_exit]
    if not m:
        return None
    entry = float(m[0].open)
    d = 1 if side == "buy" else -1
    stop = entry * (1 - d * cfg.risk.stop_loss_pct / 100)
    target = entry * (1 + d * cfg.risk.take_profit_pct / 100)
    for b in m:
        hi, lo = float(b.high), float(b.low)
        hit_stop = lo <= stop if d > 0 else hi >= stop
        hit_tgt = hi >= target if d > 0 else lo <= target
        if hit_stop:                     # if both in one bar, assume the worse
            return entry, stop, "stop", b.timestamp
        if hit_tgt:
            return entry, target, "target", b.timestamp
    return entry, float(m[-1].close), "time", m[-1].timestamp


# ----------------------------------------------------------------------------
def run_backtest(posts: List[Post], broker, groq_key: Optional[str],
                 cfg: Config = CONFIG, delay_s: int = 60, max_classify: int = 500,
                 log=print) -> List[dict]:
    os.makedirs(DATA, exist_ok=True)
    cache = {}
    if os.path.exists(CACHE):
        with open(CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    cands = [p for p in posts if candidate(p)]
    log(f"{len(posts)} posts, {len(cands)} pass the keyword prefilter")
    if len(cands) > max_classify:
        log(f"classifying the most recent {max_classify} (raise --max-classify for more)")
        cands = sorted(cands, key=lambda p: p.created_at)[-max_classify:]
    bars = Bars(broker)
    spy_cache: Dict = {}
    events = []
    for i, p in enumerate(cands, 1):
        h = hashlib.sha1(p.text.encode("utf-8")).hexdigest()
        if h in cache:
            from .classify import parse_model_output
            cls = parse_model_output(cache[h]["data"], cache[h]["method"])
        else:
            cls = classify(p.text, groq_key, cfg)
            cache[h] = {"method": cls.method, "data": {
                "market_relevant": cls.market_relevant, "new_information": cls.new_information,
                "summary": cls.summary,
                "companies": [vars(c) for c in cls.companies],
                "themes": [vars(t) for t in cls.themes]}}
        p.detected_at = p.created_at + timedelta(seconds=delay_s)
        sigs = evaluate(p, cls, lambda s: historical_context(bars, s, p, delay_s, cfg), cfg)
        for sig in sigs:
            row = {"post_id": p.id, "created_at": p.created_at.isoformat(), "rule": sig.rule,
                   "symbol": sig.symbol, "side": sig.side, "mode": sig.mode,
                   "actionable": sig.actionable, "blocked_by": "; ".join(sig.blocked_by),
                   "text": p.text[:140].replace("\n", " ")}
            if sig.actionable:
                sim = simulate(bars, sig.symbol, sig.side, p.detected_at, cfg)
                if sim:
                    entry, exitp, reason, t_out = sim
                    d = 1 if sig.side == "buy" else -1
                    gross = d * 100 * (exitp - entry) / entry
                    day = p.detected_at.astimezone(ET).date()
                    spy = spy_cache.setdefault(day, bars.minute("SPY", day))
                    s0, s1 = _close_at(spy, p.detected_at), _close_at(spy, t_out)
                    mkt = 100 * (s1 - s0) / s0 if s0 and s1 else 0.0
                    row.update(entry=entry, exit=exitp, exit_reason=reason,
                               gross_pct=round(gross, 4),
                               net_pct=round(gross - cfg.cost.round_trip_bps() / 100, 4),
                               abnormal_pct=round(gross - d * mkt, 4))
            events.append(row)
        if i % 25 == 0:
            log(f"  {i}/{len(cands)} classified")
            with open(CACHE, "w", encoding="utf-8") as f:
                json.dump(cache, f)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    out = os.path.join(DATA, "backtest_events.csv")
    if events:
        keys = sorted({k for e in events for k in e})
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(events)
        log(f"wrote {out}")
    return events


def summarize(events: List[dict], cfg: Config = CONFIG) -> List[dict]:
    by: Dict[str, List[float]] = {}
    for e in events:
        if e.get("net_pct") is not None:
            by.setdefault(e["rule"], []).append(e["net_pct"])
    return rule_report(by, cfg.promotion)
