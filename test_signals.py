"""Offline tests: no network, no keys. Run with:  python -m pytest -q"""

import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from p2c.classify import classify_lexicon, parse_model_output
from p2c.config import Config, OBSERVE, TRADE
from p2c.feeds import parse_bluesky_feed, parse_mastodon_statuses, parse_rss
from p2c.models import Classification, CompanyMention, MarketContext, Post, ThemeMention
from p2c.signals import evaluate, fade_signal
from p2c.stats import deflated_sharpe, rule_report
from p2c import tickers

NOW = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)   # 10:00 ET


def post(lag=30, author="realDonaldTrump"):
    return Post(id="p1", author=author, source="truth_api", text="x",
                created_at=NOW, detected_at=NOW + timedelta(seconds=lag))


def ctx(**kw):
    base = dict(market_open=True, minutes_since_open=30, minutes_to_close=360,
                price_now=100.0, price_at_post=100.0, price_before_post=100.0,
                avg_dollar_volume=5e8)
    base.update(kw)
    return lambda sym: MarketContext(**base)


def cls_company(stance=-0.9, intensity=0.9, action="threat", relation="named",
                new=True, ticker="LMT"):
    return Classification(market_relevant=True, new_information=new, companies=[
        CompanyMention(name="Lockheed", ticker=ticker, relation=relation, stance=stance,
                       intensity=intensity, action=action)])


# ---------------------------------------------------------------- rule A
def test_strong_negative_threat_trades():
    sigs = evaluate(post(), cls_company(), ctx(), Config())
    assert len(sigs) == 1
    s = sigs[0]
    assert (s.rule, s.side, s.mode, s.actionable) == ("company_negative", "sell", TRADE, True)


def test_slow_detection_blocks():
    s = evaluate(post(lag=600), cls_company(), ctx(), Config())[0]
    assert not s.actionable and any("fast traders" in b for b in s.blocked_by)


def test_priced_in_blocks():
    s = evaluate(post(), cls_company(), ctx(price_now=98.5), Config())[0]
    assert any("since the post" in b for b in s.blocked_by)


def test_move_before_post_blocks():
    s = evaluate(post(), cls_company(), ctx(price_before_post=101.5), Config())[0]
    assert any("BEFORE the post" in b for b in s.blocked_by)


def test_opinion_only_blocks():
    s = evaluate(post(), cls_company(action="insult"), ctx(), Config())[0]
    assert any("opinion" in b for b in s.blocked_by)


def test_repeat_information_blocks():
    s = evaluate(post(), cls_company(new=False), ctx(), Config())[0]
    assert any("known information" in b for b in s.blocked_by)


def test_weak_stance_is_not_a_candidate():
    assert evaluate(post(), cls_company(stance=-0.3), ctx(), Config()) == []


def test_market_closed_and_last_half_hour_block():
    s = evaluate(post(), cls_company(), ctx(market_open=False), Config())[0]
    assert "market closed" in s.blocked_by
    s = evaluate(post(), cls_company(), ctx(minutes_to_close=10), Config())[0]
    assert "too close to the close" in s.blocked_by


def test_short_needs_borrow():
    s = evaluate(post(), cls_company(), ctx(easy_to_borrow=False), Config())[0]
    assert any("borrow" in b for b in s.blocked_by)


def test_blocked_symbol():
    s = evaluate(post(), cls_company(ticker="DJT"), ctx(), Config())[0]
    assert any("blocked list" in b for b in s.blocked_by)


# ---------------------------------------------------------------- rule B, authors
def test_positive_observes_by_default():
    s = evaluate(post(), cls_company(stance=0.9, action="praise_policy"), ctx(), Config())[0]
    assert (s.rule, s.side, s.mode, s.actionable) == ("company_positive", "buy", OBSERVE, True)


def test_untested_author_never_trades():
    s = evaluate(post(author="someone.bsky.social"), cls_company(), ctx(), Config())[0]
    assert s.mode == OBSERVE


def test_indirect_link_observes():
    s = evaluate(post(), cls_company(relation="supplier"), ctx(), Config())[0]
    assert s.mode == OBSERVE


# ---------------------------------------------------------------- rule C
def test_theme_maps_to_etf_and_observes():
    c = Classification(market_relevant=True, new_information=True,
                       themes=[ThemeMention("military_escalation", 0.9)])
    s = evaluate(post(), c, ctx(), Config())[0]
    assert (s.rule, s.symbol, s.side, s.mode) == ("theme", "ITA", "buy", OBSERVE)


def test_conflicting_directions_cancel():
    c = Classification(market_relevant=True, new_information=True,
                       themes=[ThemeMention("military_escalation", 0.9),
                               ThemeMention("military_deescalation", 0.9)])
    sigs = evaluate(post(), c, ctx(), Config())
    assert all(any("conflicting" in b for b in s.blocked_by) for s in sigs)


# ---------------------------------------------------------------- rule D
def test_fade_requires_big_move_and_flips_side():
    m = MarketContext(market_open=True, minutes_since_open=10, minutes_to_close=300)
    assert fade_signal("company_negative", "LMT", "sell", 1.0, "p", m, Config()) is None
    s = fade_signal("company_negative", "LMT", "sell", 3.0, "p", m, Config())
    assert s.side == "buy" and s.mode == OBSERVE and s.actionable


# ---------------------------------------------------------------- classifier
def test_washington_post_is_not_amazon():
    c = classify_lexicon("The failing Washington Post is a disgrace!")
    assert all(x.ticker != "AMZN" for x in c.companies)
    c = classify_lexicon("Amazon is a terrible ripoff, investigate them!")
    assert any(x.ticker == "AMZN" and x.stance < 0 for x in c.companies)


def test_lexicon_never_claims_new_information():
    assert classify_lexicon("Boeing is out of control, cancel the order!").new_information is False


def test_model_output_is_validated():
    data = {"market_relevant": True, "new_information": True, "companies": [
        {"name": "Lockheed Martin", "ticker": "lmtx", "relation": "named", "stance": -5,
         "intensity": 3, "action": "nuke"},
        {"name": "Washington Post", "ticker": "AMZN", "relation": "brand", "stance": -1,
         "intensity": 1, "action": "threat"},
        {"name": "Acme", "ticker": "NOT A TICKER", "relation": "weird", "stance": 1,
         "intensity": 1, "action": "deal"}],
        "themes": [{"theme": "military_escalation", "strength": 2}, {"theme": "made_up"}]}
    c = parse_model_output(data, "test")
    lmt = c.companies[0]
    assert (lmt.ticker, lmt.stance, lmt.intensity, lmt.action) == ("LMT", -1.0, 1.0, "mention")
    assert all(x.name != "Washington Post" for x in c.companies)
    acme = [x for x in c.companies if x.name == "Acme"][0]
    assert acme.ticker == "" and acme.relation == "parent_inferred"
    assert [t.theme for t in c.themes] == ["military_escalation"] and c.themes[0].strength == 1.0


def test_cashtags_and_longest_name_first():
    found = {s for _, s, _ in tickers.find_companies("Lockheed Martin and $NVDA, plus Bank of America")}
    assert found == {"LMT", "NVDA", "BAC"}


# ---------------------------------------------------------------- feeds
RSS = """<?xml version="1.0"?>
<rss version="2.0" xmlns:truth="https://trumpstruth.org/ns">
<channel><title>t</title>
<item><title>a</title><link>https://www.trumpstruth.org/statuses/1</link>
<description><![CDATA[<p>Boeing is <b>out of control</b>!</p>]]></description>
<pubDate>Sun, 06 Dec 2026 21:27:28 +0000</pubDate>
<truth:originalUrl>https://truthsocial.com/@realDonaldTrump/117741482683789719</truth:originalUrl>
</item>
<item><title>b</title><link>https://www.trumpstruth.org/statuses/2</link>
<description><![CDATA[RT @someone Reposted text]]></description>
<pubDate>Sun, 06 Dec 2026 21:30:00 +0000</pubDate></item>
</channel></rss>"""


def test_rss_parse_uses_original_id_and_strips_html():
    ps = parse_rss(RSS, "realDonaldTrump", "truth_archive")
    assert len(ps) == 1                      # the RT repost is dropped
    p = ps[0]
    assert p.id == "truth:117741482683789719"
    assert p.text == "Boeing is out of control!"
    assert p.created_at == datetime(2026, 12, 6, 21, 27, 28, tzinfo=timezone.utc)


def test_mastodon_skips_reblogs_and_ids_match_archive():
    items = [{"id": "117741482683789719", "created_at": "2026-12-06T21:27:28.000Z",
              "content": "<p>Hi</p>", "url": "u"},
             {"id": "2", "created_at": "2026-12-06T21:28:00Z", "content": "", "reblog": {"x": 1}}]
    ps = parse_mastodon_statuses(items, "realDonaldTrump")
    assert [p.id for p in ps] == ["truth:117741482683789719"]


def test_bluesky_skips_reposts():
    data = {"feed": [
        {"post": {"uri": "at://did:x/app.bsky.feed.post/abc",
                  "record": {"text": "hello", "createdAt": "2026-12-01T10:00:00Z"}}},
        {"reason": {"$type": "repost"}, "post": {"uri": "at://y/app.bsky.feed.post/z",
                                                  "record": {"text": "other"}}}]}
    ps = parse_bluesky_feed(data, "someone.bsky.social")
    assert len(ps) == 1 and ps[0].url.endswith("/post/abc")


# ---------------------------------------------------------------- stats
def test_deflated_sharpe_behaves():
    good = [0.5 + 0.1 * ((i % 5) - 2) for i in range(60)]
    noise = [(-1) ** i * 0.5 for i in range(60)]
    from p2c.config import PromotionConfig
    rep = {r["rule"]: r for r in rule_report({"good": good, "noise": noise}, PromotionConfig())}
    assert rep["good"]["deflated_sharpe"] > 0.95 and rep["good"]["passes_promotion_bar"]
    assert rep["noise"]["deflated_sharpe"] < 0.5 and not rep["noise"]["passes_promotion_bar"]
    assert deflated_sharpe(0.0, 50, 0, 3, [0.0]) == 0.5


# ---------------------------------------------------------------- event study sim
def _bar(t, o, h, l, c):
    return SimpleNamespace(timestamp=t, open=o, high=h, low=l, close=c, volume=1)


class FakeBars:
    def __init__(self, rows):
        self.rows = rows

    def minute(self, symbol, day):
        return self.rows


def test_simulate_stop_target_time():
    from p2c.eventstudy import simulate
    cfg = Config()
    t0 = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)
    mk = lambda i, o, h, l, c: _bar(t0 + timedelta(minutes=i), o, h, l, c)
    # short: price rises 2% -> stop at +1.5%
    r = simulate(FakeBars([mk(1, 100, 100.5, 99.8, 100.2), mk(2, 100.2, 102, 100, 101.9)]),
                 "LMT", "sell", t0, cfg)
    assert r[2] == "stop" and abs(r[1] - 101.5) < 1e-9
    # short: price falls 3% -> target at -2.5%
    r = simulate(FakeBars([mk(1, 100, 100.1, 99, 99.2), mk(2, 99.2, 99.3, 97, 97.1)]),
                 "LMT", "sell", t0, cfg)
    assert r[2] == "target" and abs(r[1] - 97.5) < 1e-9
    # flat -> time exit at last bar's close
    r = simulate(FakeBars([mk(1, 100, 100.2, 99.9, 100.1), mk(2, 100.1, 100.2, 99.9, 100.0)]),
                 "LMT", "sell", t0, cfg)
    assert r[2] == "time" and r[1] == 100.0


def test_groq_request_and_fallback(monkeypatch):
    """Mocks Groq: first model 400s, second returns JSON. Checks the request
    shape and that a total failure falls back to the lexicon."""
    import p2c.classify as C
    calls = []

    class R:
        def __init__(self, code, payload=None, text=""):
            self.status_code, self._p, self.text = code, payload, text

        def json(self):
            return self._p

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(dict(json))
        if json["model"] == "openai/gpt-oss-120b":
            return R(503, text="over capacity")
        content = '{"market_relevant": true, "new_information": true, "companies": [' \
                  '{"name": "Boeing", "ticker": "BA", "relation": "named", "stance": -0.9,' \
                  ' "intensity": 0.9, "action": "threat"}], "themes": [], "summary": "s"}'
        return R(200, {"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(C.requests, "post", fake_post)
    c = C.classify_groq("Boeing is out of control", "k", Config())
    assert c.method == "groq:openai/gpt-oss-20b" and c.companies[0].ticker == "BA"
    assert calls[0]["reasoning_effort"] == "low" and calls[0]["include_reasoning"] is False
    monkeypatch.setattr(C.requests, "post", lambda *a, **k: R(500, text="down"))
    c = C.classify_groq("Boeing is out of control", "k", Config())
    assert c.method == "lexicon" and "Groq failed" in c.error
