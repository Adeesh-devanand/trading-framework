"""Decision ledger and outcome tracking in SQLite. No LLM involved."""

import json
import os
import sqlite3

from .util import STATE, et_date_from_ms, utc_now_iso

DB = os.path.join(STATE, "desk.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  run_id TEXT UNIQUE,
  ticker TEXT NOT NULL,
  decided_at TEXT NOT NULL,
  as_of_date TEXT NOT NULL,
  price REAL NOT NULL,
  benchmark_price REAL,
  action TEXT NOT NULL,
  conviction TEXT,
  confidence REAL,
  current_pct REAL,
  target_pct REAL,
  stop_price REAL,
  summary TEXT,
  detail_json TEXT
);
CREATE TABLE IF NOT EXISTS outcomes (
  decision_id INTEGER NOT NULL REFERENCES decisions(id),
  horizon_days INTEGER NOT NULL,
  end_date TEXT NOT NULL,
  price REAL NOT NULL,
  benchmark_price REAL,
  ret REAL NOT NULL,
  benchmark_ret REAL,
  excess REAL,
  verdict TEXT NOT NULL,
  PRIMARY KEY (decision_id, horizon_days)
);
"""


def connect():
    os.makedirs(STATE, exist_ok=True)
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    return db


def record_decision(db, entry):
    cur = db.execute(
        """INSERT OR IGNORE INTO decisions (run_id, ticker, decided_at, as_of_date, price, benchmark_price,
             action, conviction, confidence, current_pct, target_pct, stop_price, summary, detail_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (entry["run_id"], entry["ticker"], entry.get("decided_at") or utc_now_iso(), entry["as_of_date"],
         entry["price"], entry.get("benchmark_price"), entry["action"], entry.get("conviction"),
         entry.get("confidence"), entry.get("current_pct"), entry.get("target_pct"),
         entry.get("stop_price"), entry.get("summary"), json.dumps(entry.get("detail") or {})))
    db.commit()
    return cur.rowcount == 1


def _verdict(action, excess):
    if excess is None:
        return "unscored"
    if action == "BUY":
        return "right" if excess > 0 else "wrong"
    if action in ("SELL", "TRIM"):
        return "right" if excess < 0 else "wrong"
    if abs(excess) < 0.02:
        return "flat"
    return "missed_upside" if excess > 0 else "avoided_loss"


def _close_after(bars, as_of, n):
    """Close n trading bars after the bar dated as_of, or None if not yet available."""
    dates = [str(et_date_from_ms(b["t"])) for b in bars]
    if as_of not in dates:
        return None, None
    i = dates.index(as_of) + n
    if i >= len(bars):
        return None, None
    return dates[i], float(bars[i]["c"])


def update_outcomes(db, horizons, bars_for, bench_bars):
    """Score every decision whose horizon has elapsed. bars_for(ticker) returns complete daily bars."""
    added = 0
    rows = db.execute("SELECT * FROM decisions ORDER BY id").fetchall()
    cache = {}
    for d in rows:
        done = {r["horizon_days"] for r in db.execute(
            "SELECT horizon_days FROM outcomes WHERE decision_id=?", (d["id"],))}
        todo = [h for h in horizons if h not in done]
        if not todo:
            continue
        if d["ticker"] not in cache:
            cache[d["ticker"]] = bars_for(d["ticker"])
        bars = cache[d["ticker"]]
        for h in todo:
            end, px = _close_after(bars, d["as_of_date"], h)
            if px is None:
                continue
            _, bpx = _close_after(bench_bars, d["as_of_date"], h)
            r = px / d["price"] - 1
            br = (bpx / d["benchmark_price"] - 1) if bpx and d["benchmark_price"] else None
            ex = (r - br) if br is not None else None
            db.execute("INSERT INTO outcomes VALUES (?,?,?,?,?,?,?,?,?)",
                       (d["id"], h, end, px, bpx, r, br, ex, _verdict(d["action"], ex)))
            added += 1
    db.commit()
    return added


def history_for(db, ticker, limit=5):
    out = []
    for d in db.execute("SELECT * FROM decisions WHERE ticker=? ORDER BY as_of_date DESC, id DESC LIMIT ?",
                        (ticker, limit)):
        outs = {r["horizon_days"]: {"ret": r["ret"], "excess": r["excess"], "verdict": r["verdict"]}
                for r in db.execute("SELECT * FROM outcomes WHERE decision_id=?", (d["id"],))}
        out.append({"as_of_date": d["as_of_date"], "action": d["action"], "conviction": d["conviction"],
                    "price": d["price"], "target_pct": d["target_pct"], "summary": d["summary"],
                    "outcomes": outs})
    return out


def scorecard(db, horizon=21):
    rows = db.execute(
        """SELECT d.action, o.verdict, o.excess FROM decisions d
           JOIN outcomes o ON o.decision_id = d.id WHERE o.horizon_days = ?""", (horizon,)).fetchall()
    total = db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    by = {}
    for r in rows:
        s = by.setdefault(r["action"], {"n": 0, "right": 0, "excess_sum": 0.0, "verdicts": {}})
        s["n"] += 1
        s["right"] += r["verdict"] == "right"
        s["excess_sum"] += r["excess"] or 0
        s["verdicts"][r["verdict"]] = s["verdicts"].get(r["verdict"], 0) + 1
    summary = {a: {"scored": s["n"],
                   "hit_rate": (s["right"] / s["n"]) if a in ("BUY", "SELL", "TRIM") and s["n"] else None,
                   "avg_excess_vs_benchmark": s["excess_sum"] / s["n"] if s["n"] else None,
                   "verdicts": s["verdicts"]} for a, s in by.items()}
    return {"horizon_days": horizon, "decisions_total": total, "scored": len(rows), "by_action": summary}
