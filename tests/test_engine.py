"""Engine flow with a fake broker and fake feeds: warm start, trade, shadow,
time exit, kill switch. No network."""

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from p2c.config import Config
from p2c.engine import Engine
from p2c.journal import Journal
from p2c.models import MarketContext, Post


class FakeBroker:
    def __init__(self):
        self.orders, self.closed = [], []
        self.eq = 100_000.0
        self.minutes_to_close = 300

    def equity(self):
        return self.eq

    def clock(self):
        now = datetime.now(timezone.utc)
        return SimpleNamespace(is_open=True, next_close=now + timedelta(minutes=self.minutes_to_close))

    def minutes_since_open(self, now):
        return 60

    def context(self, sym, post_time):
        return MarketContext(market_open=True, minutes_since_open=60, minutes_to_close=300,
                             price_now=100.0, price_at_post=100.0, price_before_post=100.0,
                             avg_dollar_volume=1e9)

    def latest_price(self, sym):
        return 99.0

    def submit_bracket(self, sym, side, notional, price):
        self.orders.append((sym, side, notional))
        return SimpleNamespace(id=f"o{len(self.orders)}"), int(notional // price)

    def order_status(self, oid):
        return "filled", 100.0, None

    def close_app_position(self, oid, sym, side, qty):
        self.closed.append((oid, sym, side, qty))


class FakeHub:
    def __init__(self):
        self.posts, self.health = [], {}

    def poll(self):
        return list(self.posts)


def make_post(pid, text, lag=20):
    now = datetime.now(timezone.utc)
    return Post(id=pid, author="realDonaldTrump", source="truth_api", text=text,
                created_at=now - timedelta(seconds=lag), detected_at=now)


def fake_classify(text, key, cfg):
    from p2c.models import Classification, CompanyMention, ThemeMention
    if "Lockheed" in text:
        return Classification(True, True, [CompanyMention("Lockheed", "LMT", "named", -0.9, 0.9,
                                                          "threat")], [], "", "fake")
    if "Iran" in text:
        return Classification(True, True, [], [ThemeMention("military_escalation", 0.9)], "", "fake")
    return Classification(False, False, [], [], "", "fake")


def build(monkeypatch):
    import p2c.engine as E
    monkeypatch.setattr(E, "classify", fake_classify)
    j = Journal(os.path.join(tempfile.mkdtemp(), "j.db"))
    eng = Engine(Config(), j, FakeBroker())
    eng.hub = FakeHub()
    return eng, j


def test_full_cycle(monkeypatch):
    eng, j = build(monkeypatch)
    eng.hub.posts = [make_post("old", "Lockheed is a disaster")]
    eng.step()                                   # warm start: recorded, not traded
    assert eng.broker.orders == [] and j.seen("old")

    eng.hub.posts.append(make_post("n1", "Lockheed F-35 costs are out of control. Cancel!"))
    eng.hub.posts.append(make_post("n2", "Iran will be hit very hard"))
    eng.step()
    assert eng.broker.orders and eng.broker.orders[0][:2] == ("LMT", "sell")
    assert abs(eng.broker.orders[0][2] - 5000) < 1e-6           # 5% of 100k
    kinds = sorted(t["kind"] for t in j.open_trades())
    assert kinds == ["live", "shadow"]                          # theme observed, not traded

    eng.broker.minutes_to_close = 3                             # time exit window
    eng.step()
    assert eng.broker.closed and eng.broker.closed[0][1] == "LMT"
    assert j.open_trades() == []
    t = [x for x in j.trades() if x["kind"] == "live"][0]
    assert t["exit_reason"] == "time exit" and t["net_ret_pct"] is not None


def test_kill_switch(monkeypatch):
    eng, j = build(monkeypatch)
    eng.step()                                   # warm
    eng.broker.eq = 100_000
    eng._risk_check()
    eng.broker.eq = 96_000                       # -4% on the day > 3% halt
    eng._risk_check()
    assert eng.halted and "daily loss" in eng.halt_reason
    eng.hub.posts = [make_post("n3", "Lockheed is ripping us off, cancel the contract!")]
    eng.step()
    assert eng.broker.orders == []               # halted: nothing sent
    assert any(t["kind"] == "shadow" for t in j.trades())


def test_caps(monkeypatch):
    eng, j = build(monkeypatch)
    eng.cfg.risk.max_new_trades_per_day = 1
    eng.step()
    eng.hub.posts = [make_post("a", "Lockheed is terrible, cancel!")]
    eng.step()
    # Same symbol again from a new post: not doubled up.
    eng.hub.posts.append(make_post("b", "Lockheed must be punished, cancel!"))
    eng.step()
    assert len(eng.broker.orders) == 1
