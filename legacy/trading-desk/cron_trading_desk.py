"""Trading desk cron entry points. No LLM tokens are spent here; the LLM steps run in the workflow.

launch(ctx):  ctx.message = comma-separated tickers. Builds each packet (prepare.py logic),
              starts the trading-desk workflow with it, and records the run as pending.
collect(ctx): records every finished pending run in the ledger, saves its report, scores
              elapsed outcomes, and notifies once per finished run.
"""

import json
import os
import re
import sys

sys.path.insert(0, "/home/ec2-user/workplace/trading-desk")

from kiro_crew.cron_script import Report, Skip  # noqa: E402

from desk import ibkr, memory  # noqa: E402
from desk.util import STATE, load_config  # noqa: E402
import prepare  # noqa: E402

WORKFLOW = "/home/ec2-user/workplace/trading-desk/workflow.py"
PENDING = os.path.join(STATE, "pending.json")
REPORTS = os.path.join(STATE, "reports")


def _load_pending():
    try:
        with open(PENDING) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save_pending(items):
    os.makedirs(STATE, exist_ok=True)
    tmp = PENDING + ".tmp"
    with open(tmp, "w") as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, PENDING)


def launch(ctx):
    cfg = load_config()
    tickers = [t.strip().upper() for t in (ctx.message or "").split(",") if t.strip()]
    if not tickers:
        raise Report("trading desk: no tickers given in the job message")
    if not ibkr.authenticated():
        raise Report("trading desk: IBKR is not logged in, so no runs were started")
    with open(WORKFLOW) as f:
        source = f.read()
    pending = _load_pending()
    started, failed = [], []
    for t in tickers:
        if any(p["ticker"] == t and p.get("status") == "running" for p in pending):
            failed.append(f"{t}: a run is already pending")
            continue
        try:
            packet = prepare.build(t, cfg)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            failed.append(f"{t}: packet failed ({e})")
            continue
        path = os.path.join(STATE, "packets", f"{t}-{packet['as_of_date']}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(packet, f, indent=1)
        run_key = f"{t}-{packet['as_of_date']}-{packet['built_at']}"
        out = ctx.call_tool("kirocrew-core", "workflow_run", {
            "source": source, "name": f"trading-desk {t}", "title": f"Trading desk: {t}",
            "args": {"packet": packet, "run_id": run_key}})
        m = re.search(r"`(wf_[0-9A-Za-z_]+)`", out or "")
        if not m:
            failed.append(f"{t}: workflow did not start ({(out or '')[:200]})")
            continue
        pending.append({"ticker": t, "wf": m.group(1), "run_key": run_key, "packet": path,
                        "status": "running"})
        started.append(f"{t} ({m.group(1)})")
    _save_pending(pending)
    raise Report("trading desk: started " + (", ".join(started) or "nothing")
                 + ("; problems: " + "; ".join(failed) if failed else ""))


def collect(ctx):
    cfg = load_config()
    pending = _load_pending()
    db = memory.connect()
    done_msgs, still = [], []
    for p in pending:
        if p.get("status") != "running":
            continue
        raw = ctx.call_tool("kirocrew-core", "workflow_result", {"run_id": p["wf"]})
        try:
            res = json.loads(raw)
        except (TypeError, ValueError):
            still.append(p)
            continue
        status = res.get("status")
        if status in ("running", "paused"):
            still.append(p)
            continue
        result = res.get("result") or {}
        entry = result.get("ledger_entry")
        if status == "finished" and entry:
            memory.record_decision(db, entry)
            os.makedirs(REPORTS, exist_ok=True)
            rpath = os.path.join(REPORTS, f"{p['ticker']}-{entry['as_of_date']}.md")
            with open(rpath, "w") as f:
                f.write(result.get("report_markdown", ""))
            done_msgs.append(f"{p['ticker']}: {entry['action']} ({entry.get('conviction')}), target "
                             f"{entry['target_pct'] * 100:.1f}% of NAV. Report: {rpath}")
        else:
            done_msgs.append(f"{p['ticker']}: run {p['wf']} ended {status} without a decision "
                             f"({(result.get('error') or res.get('error') or '')[:150]})")
    _save_pending(still)
    scored = 0
    if ibkr.authenticated():
        def bars(conid):
            snap = ibkr.snapshot(conid)
            raw, _ = ibkr.history(conid, "1y", "1d")
            return ibkr.complete_bars(raw, snap)[0]
        bench = bars(cfg["benchmark"]["conid"])
        scored = memory.update_outcomes(db, cfg["horizons_days"], lambda t: bars(ibkr.us_conid(t)), bench)
    if not done_msgs and not scored:
        raise Skip()
    raise Report("trading desk: " + " | ".join(done_msgs)
                 + (f" | scored {scored} outcomes" if scored else ""))
