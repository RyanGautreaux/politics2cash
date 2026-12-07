"""
server.py -- local dashboard API for Politics2Cash.

Binds to 127.0.0.1 only. API keys typed into the dashboard stay IN MEMORY
unless you tick "save to keys.py" (a gitignored file next to the code).
"""

import logging
import os

from flask import Flask, jsonify, request, send_from_directory

from p2c.classify import classify
from p2c.config import CONFIG
from p2c.engine import Engine
from p2c.journal import Journal
from p2c.models import Post
from p2c.signals import evaluate
from p2c.stats import rule_report

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app = Flask(__name__, static_folder=None)
JOURNAL = Journal()
BOT = Engine(CONFIG, JOURNAL)


@app.route("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.route("/api/keys", methods=["POST"])
def api_keys():
    b = request.get_json(force=True) or {}
    if b.get("alpaca_key") and b.get("alpaca_secret"):
        os.environ["ALPACA_API_KEY"] = b["alpaca_key"].strip()
        os.environ["ALPACA_SECRET_KEY"] = b["alpaca_secret"].strip()
        BOT.broker.reset()
    if b.get("groq_key"):
        BOT.groq_key = b["groq_key"].strip()
    saved = False
    if b.get("save"):
        path = os.path.join(HERE, "p2c", "keys.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Local secrets. Gitignored. Delete this file to forget them.\n")
            f.write(f"API_KEY = {os.environ.get('ALPACA_API_KEY', '')!r}\n")
            f.write(f"SECRET_KEY = {os.environ.get('ALPACA_SECRET_KEY', '')!r}\n")
            f.write(f"GROQ_API_KEY = {(BOT.groq_key or '')!r}\n")
        saved = True
    return jsonify({"ok": True, "saved_to_disk": saved})


@app.route("/api/state")
def api_state():
    acct = None
    try:
        a = BOT.broker.trading().get_account()
        acct = {"equity": float(a.equity), "cash": float(a.cash),
                "status": str(a.status).split(".")[-1]}
    except Exception as e:
        acct = {"error": str(e)[:120]}
    return jsonify({
        "status": BOT.status(), "account": acct,
        "posts": JOURNAL.recent_posts(30), "signals": JOURNAL.recent_signals(40),
        "trades": JOURNAL.trades(60), "lag": JOURNAL.lag_stats(),
    })


@app.route("/api/stats")
def api_stats():
    return jsonify(rule_report(JOURNAL.closed_returns_by_rule(), CONFIG.promotion))


@app.route("/api/start", methods=["POST"])
def api_start():
    BOT.start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    BOT.stop()
    return jsonify({"ok": True})


@app.route("/api/flatten", methods=["POST"])
def api_flatten():
    BOT.flatten()
    return jsonify({"ok": True})


@app.route("/api/resume", methods=["POST"])
def api_resume():
    BOT.halted, BOT.halt_reason = False, ""
    return jsonify({"ok": True})


@app.route("/api/try", methods=["POST"])
def api_try():
    """Classify pasted text and show what each rule would do, without market
    data and without trading. For checking the classifier by eye."""
    from datetime import datetime, timezone
    text = (request.get_json(force=True) or {}).get("text", "")
    cls = classify(text, BOT._groq(), CONFIG)
    now = datetime.now(timezone.utc)
    p = Post(id="try", author="realDonaldTrump", source="manual", text=text,
             created_at=now, detected_at=now)
    sigs = evaluate(p, cls, lambda s: None, CONFIG)
    return jsonify({"classification": cls.to_dict(),
                    "signals": [s.to_dict() for s in sigs]})


def run_server(host="127.0.0.1", port=5112):
    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    run_server()
