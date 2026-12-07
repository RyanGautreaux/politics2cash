"""
broker.py -- the only file that talks to Alpaca.

Paper unless config.account.live is True. Orders carry a client_order_id that
starts with "p2c-", and the app only ever closes the quantity it opened, so
anything else you hold in the account is left alone.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import Config, CONFIG
from .models import MarketContext

HERE = os.path.dirname(os.path.abspath(__file__))


def get_keys():
    """Alpaca keys: env vars first, then p2c/keys.py (gitignored)."""
    k, s = os.environ.get("ALPACA_API_KEY"), os.environ.get("ALPACA_SECRET_KEY")
    if k and s:
        return k, s
    try:
        from . import keys  # type: ignore
        return getattr(keys, "API_KEY", None), getattr(keys, "SECRET_KEY", None)
    except Exception:
        return None, None


def get_groq_key():
    k = os.environ.get("GROQ_API_KEY")
    if k:
        return k
    try:
        from . import keys  # type: ignore
        return getattr(keys, "GROQ_API_KEY", None)
    except Exception:
        return None


class Broker:
    def __init__(self, cfg: Config = CONFIG):
        self.cfg = cfg
        self._trading = None
        self._data = None
        self._asset_cache = {}
        self._adv_cache = {}

    # ---- clients ----
    def trading(self):
        if self._trading is None:
            from alpaca.trading.client import TradingClient
            k, s = get_keys()
            if not (k and s):
                raise RuntimeError("No Alpaca keys set.")
            self._trading = TradingClient(k, s, paper=not self.cfg.account.live)
        return self._trading

    def data(self):
        if self._data is None:
            from alpaca.data.historical import StockHistoricalDataClient
            k, s = get_keys()
            if not (k and s):
                raise RuntimeError("No Alpaca keys set.")
            self._data = StockHistoricalDataClient(k, s)
        return self._data

    def reset(self):
        self._trading = self._data = None

    # ---- account ----
    def equity(self) -> float:
        return float(self.trading().get_account().equity)

    def clock(self):
        return self.trading().get_clock()

    def minutes_since_open(self, now: datetime) -> float:
        """From the exchange calendar, so half-days are handled."""
        from alpaca.trading.requests import GetCalendarRequest
        try:
            from zoneinfo import ZoneInfo
            et = ZoneInfo("America/New_York")
            day = now.astimezone(et).date()
            cal = self.trading().get_calendar(GetCalendarRequest(start=day, end=day))
            if cal:
                op = cal[0].open
                if op.tzinfo is None:
                    op = op.replace(tzinfo=et)
                return (now - op).total_seconds() / 60.0
        except Exception:
            pass
        return 60.0   # unknown: assume past the opening minutes

    # ---- market data ----
    def latest_price(self, symbol: str) -> Optional[float]:
        from alpaca.data.requests import StockLatestTradeRequest
        from alpaca.data.enums import DataFeed
        try:
            t = self.data().get_stock_latest_trade(
                StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX))
            return float(t[symbol].price)
        except Exception:
            return None

    def price_at(self, symbol: str, when: datetime) -> Optional[float]:
        """Close of the last 1-minute bar at or before `when`."""
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        from alpaca.data.enums import DataFeed
        try:
            bars = self.data().get_stock_bars(StockBarsRequest(
                symbol_or_symbols=symbol, timeframe=TimeFrame.Minute,
                start=when - timedelta(minutes=15), end=when, feed=DataFeed.IEX))
            rows = bars.data.get(symbol, [])
            return float(rows[-1].close) if rows else None
        except Exception:
            return None

    def avg_dollar_volume(self, symbol: str) -> Optional[float]:
        today = datetime.now(timezone.utc).date()
        hit = self._adv_cache.get(symbol)
        if hit and hit[0] == today:
            return hit[1]
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        from alpaca.data.enums import DataFeed
        try:
            bars = self.data().get_stock_bars(StockBarsRequest(
                symbol_or_symbols=symbol, timeframe=TimeFrame.Day,
                start=datetime.now(timezone.utc) - timedelta(days=40), feed=DataFeed.IEX))
            rows = bars.data.get(symbol, [])[-20:]
            # IEX is a slice of total volume; scale up roughly (IEX share of
            # US volume is a few percent). Conservative: x20.
            adv = 20.0 * sum(float(b.close) * float(b.volume) for b in rows) / max(1, len(rows))
            self._adv_cache[symbol] = (today, adv)
            return adv
        except Exception:
            return None

    def asset(self, symbol: str):
        if symbol not in self._asset_cache:
            try:
                self._asset_cache[symbol] = self.trading().get_asset(symbol)
            except Exception:
                self._asset_cache[symbol] = None
        return self._asset_cache[symbol]

    def context(self, symbol: str, post_time: datetime) -> Optional[MarketContext]:
        a = self.asset(symbol)
        if a is None:
            return MarketContext(market_open=False, minutes_since_open=0,
                                 minutes_to_close=0, tradable=False,
                                 shortable=False, easy_to_borrow=False)
        clk = self.clock()
        now = datetime.now(timezone.utc)
        mins_to_close = (clk.next_close - now).total_seconds() / 60.0
        mins_since_open = self.minutes_since_open(now) if clk.is_open else 0.0
        before = post_time - timedelta(minutes=self.cfg.signal.pre_post_window_minutes)
        return MarketContext(
            market_open=bool(clk.is_open),
            minutes_since_open=mins_since_open,
            minutes_to_close=mins_to_close if clk.is_open else 0.0,
            price_now=self.latest_price(symbol),
            price_at_post=self.price_at(symbol, post_time) if clk.is_open else None,
            price_before_post=self.price_at(symbol, before) if clk.is_open else None,
            avg_dollar_volume=self.avg_dollar_volume(symbol),
            tradable=bool(getattr(a, "tradable", False)),
            shortable=bool(getattr(a, "shortable", False)),
            easy_to_borrow=bool(getattr(a, "easy_to_borrow", False)),
        )

    # ---- orders ----
    def submit_bracket(self, symbol: str, side: str, notional_usd: float,
                       price: float):
        """Market entry with stop-loss and take-profit legs. Whole shares,
        because Alpaca does not allow fractional shorts or fractional brackets."""
        from alpaca.trading.requests import (MarketOrderRequest, TakeProfitRequest,
                                             StopLossRequest)
        from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass
        qty = int(notional_usd // price)
        if qty < 1:
            raise ValueError(f"position size ${notional_usd:.0f} buys < 1 share of {symbol}")
        r = self.cfg.risk
        if side == "buy":
            tp, sl = price * (1 + r.take_profit_pct / 100), price * (1 - r.stop_loss_pct / 100)
        else:
            tp, sl = price * (1 - r.take_profit_pct / 100), price * (1 + r.stop_loss_pct / 100)
        req = MarketOrderRequest(
            symbol=symbol, qty=qty,
            side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
            time_in_force=TimeInForce.DAY, order_class=OrderClass.BRACKET,
            take_profit=TakeProfitRequest(limit_price=round(tp, 2)),
            stop_loss=StopLossRequest(stop_price=round(sl, 2)),
            client_order_id="p2c-" + uuid.uuid4().hex[:20],
        )
        return self.trading().submit_order(req), qty

    def order_status(self, order_id: str):
        """Return (status, filled_avg_price, exit_leg_fill_price or None)."""
        from alpaca.trading.requests import GetOrderByIdRequest
        try:
            o = self.trading().get_order_by_id(order_id, GetOrderByIdRequest(nested=True))
        except Exception:
            return None, None, None
        exit_px = None
        for leg in (getattr(o, "legs", None) or []):
            if str(getattr(leg, "status", "")).endswith("filled") and leg.filled_avg_price:
                exit_px = float(leg.filled_avg_price)
        fill = float(o.filled_avg_price) if o.filled_avg_price else None
        return str(o.status), fill, exit_px

    def close_app_position(self, order_id: str, symbol: str, side: str, qty: float):
        """Cancel the bracket's remaining legs, then flatten exactly qty."""
        from alpaca.trading.requests import MarketOrderRequest
        from alpaca.trading.enums import OrderSide, TimeInForce
        try:
            from alpaca.trading.requests import GetOrderByIdRequest
            o = self.trading().get_order_by_id(order_id, GetOrderByIdRequest(nested=True))
            for leg in (getattr(o, "legs", None) or []):
                if str(leg.status).split(".")[-1].lower() in ("new", "accepted", "held",
                                                               "partially_filled"):
                    self.trading().cancel_order_by_id(leg.id)
        except Exception:
            pass
        exit_side = OrderSide.SELL if side == "buy" else OrderSide.BUY
        return self.trading().submit_order(MarketOrderRequest(
            symbol=symbol, qty=qty, side=exit_side, time_in_force=TimeInForce.DAY,
            client_order_id="p2c-x-" + uuid.uuid4().hex[:18]))
