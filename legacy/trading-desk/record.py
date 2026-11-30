#!/usr/bin/env python3
"""Write workflow decisions to the ledger and score past decisions. No LLM is involved.

Usage:
  record.py --entry FILE      add a ledger_entry JSON (the workflow's ledger_entry output)
  record.py --outcomes        score every decision whose horizons have elapsed
  record.py --scorecard       print the track record
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from desk import ibkr, memory  # noqa: E402
from desk.util import load_config  # noqa: E402


def complete_bars_for(conid):
    snap = ibkr.snapshot(conid)
    raw, _ = ibkr.history(conid, "1y", "1d")
    bars, _ = ibkr.complete_bars(raw, snap)
    return bars


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entry")
    ap.add_argument("--outcomes", action="store_true")
    ap.add_argument("--scorecard", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    db = memory.connect()
    out = {}
    if a.entry:
        with open(a.entry) as f:
            entry = json.load(f)
        out["recorded"] = memory.record_decision(db, entry)
    if a.outcomes:
        if not ibkr.authenticated():
            raise SystemExit("IBKR is not logged in; outcomes not updated")
        bench = complete_bars_for(cfg["benchmark"]["conid"])
        out["outcomes_added"] = memory.update_outcomes(
            db, cfg["horizons_days"], lambda t: complete_bars_for(ibkr.us_conid(t)), bench)
    if a.scorecard or not (a.entry or a.outcomes):
        out["scorecard"] = {h: memory.scorecard(db, h) for h in cfg["horizons_days"]}
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
