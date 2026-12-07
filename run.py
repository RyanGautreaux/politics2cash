#!/usr/bin/env python3
"""
run.py -- command line for Politics2Cash.

    python run.py try "text of a post"        classify one post, show the rules' verdicts
    python run.py poll                         fetch feeds once and print new posts
    python run.py live                         run the engine headless (Ctrl-C to stop)
    python run.py evaluate                     per-rule record from the journal
    python run.py backtest --posts FILE        event study on past posts (needs Alpaca keys)
    python run.py backtest --from-journal      same, on every post the app has journaled
"""

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone

from p2c.broker import Broker, get_groq_key
from p2c.classify import classify
from p2c.config import CONFIG
from p2c.feeds import FeedHub
from p2c.journal import Journal
from p2c.models import Post
from p2c.signals import evaluate
from p2c.stats import rule_report


def cmd_try(args):
    now = datetime.now(timezone.utc)
    text = " ".join(args.text)
    cls = classify(text, get_groq_key(), CONFIG)
    p = Post(id="try", author="realDonaldTrump", source="manual", text=text,
             created_at=now, detected_at=now)
    print(json.dumps(cls.to_dict(), indent=2))
    for s in evaluate(p, cls, lambda sym: None, CONFIG):
        print(f"\n{s.rule}: {s.side.upper()} {s.symbol} [{s.mode}]")
        for r in s.reasons:
            print("   +", r)
        for b in s.blocked_by:
            print("   x", b)


def cmd_poll(args):
    hub = FeedHub(CONFIG)
    posts = hub.poll()
    print(json.dumps(hub.health, indent=2))
    for p in posts[-10:]:
        print(f"\n[{p.created_at:%Y-%m-%d %H:%M} UTC | seen +{p.lag_seconds:.0f}s | {p.source}]")
        print(p.text[:300])


def cmd_live(args):
    from p2c.engine import Engine
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    eng = Engine(CONFIG)
    print("Mode:", "LIVE (REAL MONEY)" if CONFIG.account.live else "PAPER")
    eng.start()
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        eng.stop()


def cmd_evaluate(args):
    rep = rule_report(Journal().closed_returns_by_rule(), CONFIG.promotion)
    if not rep:
        print("No closed trades yet. Let the app run (paper) and come back.")
    for r in rep:
        print(json.dumps(r))


def cmd_backtest(args):
    from p2c.eventstudy import load_posts, posts_from_journal, run_backtest, summarize
    posts = posts_from_journal(Journal()) if args.from_journal else load_posts(args.posts)
    if args.start:
        cut = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
        posts = [p for p in posts if p.created_at >= cut]
    key = get_groq_key()
    if not key:
        print("No GROQ_API_KEY: using the lexicon classifier. It marks every post as "
              "not new information, so company rules will be filtered out. Set a key.")
    events = run_backtest(posts, Broker(CONFIG), key, CONFIG, delay_s=args.delay,
                          max_classify=args.max_classify)
    n_act = sum(1 for e in events if e.get("actionable"))
    print(f"\n{len(events)} candidate signals, {n_act} passed every filter.")
    for r in summarize(events, CONFIG):
        print(json.dumps(r))


def main():
    ap = argparse.ArgumentParser(description="Politics2Cash")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("try"); t.add_argument("text", nargs="+"); t.set_defaults(f=cmd_try)
    sub.add_parser("poll").set_defaults(f=cmd_poll)
    sub.add_parser("live").set_defaults(f=cmd_live)
    sub.add_parser("evaluate").set_defaults(f=cmd_evaluate)
    b = sub.add_parser("backtest")
    g = b.add_mutually_exclusive_group(required=True)
    g.add_argument("--posts", help="JSON or CSV of past posts (created_at, text)")
    g.add_argument("--from-journal", action="store_true")
    b.add_argument("--start", help="only posts on/after YYYY-MM-DD")
    b.add_argument("--delay", type=int, default=60,
                   help="seconds between a post and when you would have seen it (default 60)")
    b.add_argument("--max-classify", type=int, default=500)
    b.set_defaults(f=cmd_backtest)
    args = ap.parse_args()
    args.f(args)


if __name__ == "__main__":
    sys.exit(main())
