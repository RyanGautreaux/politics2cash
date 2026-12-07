"""
journal.py -- everything the app sees and does, in one SQLite file.

The journal is the evidence base for promoting or killing a rule. Nothing is
ever deleted from it by the app.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import List, Optional

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(HERE, "data", "journal.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY, author TEXT, source TEXT, text TEXT, url TEXT,
  created_at TEXT, detected_at TEXT, lag_seconds REAL,
  classification TEXT, warm_start INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS signals (
  rowid INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, post_id TEXT, rule TEXT,
  symbol TEXT, side TEXT, mode TEXT, actionable INTEGER, reasons TEXT, blocked_by TEXT
);
CREATE TABLE IF NOT EXISTS trades (
  rowid INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, rule TEXT, post_id TEXT,
  symbol TEXT, side TEXT, qty REAL, entry_ts TEXT, entry_price REAL,
  exit_ts TEXT, exit_price REAL, exit_reason TEXT, order_id TEXT,
  gross_ret_pct REAL, net_ret_pct REAL, status TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, path: str = DEFAULT_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ---- posts ----
    def seen(self, post_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is not None

    def add_post(self, post, classification=None, warm_start=False):
        d = post.to_dict()
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO posts VALUES (?,?,?,?,?,?,?,?,?,?)",
                (d["id"], d["author"], d["source"], d["text"], d["url"], d["created_at"],
                 d["detected_at"], d["lag_seconds"],
                 json.dumps(classification.to_dict()) if classification else None,
                 1 if warm_start else 0))

    def recent_posts(self, limit=40) -> List[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM posts WHERE warm_start=0 ORDER BY created_at DESC "
                             "LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["classification"] = json.loads(d["classification"]) if d["classification"] else None
            out.append(d)
        return out

    def lag_stats(self) -> dict:
        with self._conn() as c:
            rows = c.execute("SELECT source, lag_seconds FROM posts WHERE warm_start=0").fetchall()
        by = {}
        for r in rows:
            by.setdefault(r["source"], []).append(r["lag_seconds"])
        out = {}
        for s, v in by.items():
            v = sorted(v)
            out[s] = {"n": len(v), "median_s": v[len(v) // 2]}
        return out

    # ---- signals ----
    def add_signal(self, sig):
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO signals (ts,post_id,rule,symbol,side,mode,actionable,reasons,"
                      "blocked_by) VALUES (?,?,?,?,?,?,?,?,?)",
                      (_now(), sig.post_id, sig.rule, sig.symbol, sig.side, sig.mode,
                       1 if sig.actionable else 0, json.dumps(sig.reasons),
                       json.dumps(sig.blocked_by)))

    def recent_signals(self, limit=60) -> List[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM signals ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reasons"] = json.loads(d["reasons"])
            d["blocked_by"] = json.loads(d["blocked_by"])
            out.append(d)
        return out

    # ---- trades (kind = "live" for broker orders, "shadow" for observe) ----
    def open_trade(self, kind, rule, post_id, symbol, side, qty, entry_price,
                   order_id="") -> int:
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO trades (kind,rule,post_id,symbol,side,qty,entry_ts,entry_price,"
                "order_id,status) VALUES (?,?,?,?,?,?,?,?,?, 'open')",
                (kind, rule, post_id, symbol, side, qty, _now(), entry_price, order_id))
            return cur.lastrowid

    def close_trade(self, rowid: int, exit_price: Optional[float], reason: str,
                    round_trip_bps: float):
        with self._lock, self._conn() as c:
            r = c.execute("SELECT side, entry_price FROM trades WHERE rowid=?", (rowid,)).fetchone()
            gross = net = None
            if r and r["entry_price"] and exit_price:
                d = 1 if r["side"] == "buy" else -1
                gross = d * 100.0 * (exit_price - r["entry_price"]) / r["entry_price"]
                net = gross - round_trip_bps / 100.0
            c.execute("UPDATE trades SET exit_ts=?, exit_price=?, exit_reason=?, gross_ret_pct=?,"
                      " net_ret_pct=?, status='closed' WHERE rowid=?",
                      (_now(), exit_price, reason, gross, net, rowid))

    def open_trades(self, kind=None) -> List[dict]:
        q = "SELECT * FROM trades WHERE status='open'"
        args = ()
        if kind:
            q += " AND kind=?"
            args = (kind,)
        with self._conn() as c:
            return [dict(r) for r in c.execute(q, args).fetchall()]

    def trades(self, limit=200) -> List[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM trades ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()]

    def closed_returns_by_rule(self) -> dict:
        with self._conn() as c:
            rows = c.execute("SELECT kind, rule, net_ret_pct FROM trades WHERE status='closed' "
                             "AND net_ret_pct IS NOT NULL").fetchall()
        out = {}
        for r in rows:
            out.setdefault(r["rule"], []).append(r["net_ret_pct"])
        return out

    def trades_today(self, kind="live") -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM trades WHERE kind=? AND entry_ts LIKE ?",
                             (kind, today + "%")).fetchone()[0]
