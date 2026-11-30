#!/usr/bin/env python3
"""Build a trade-call ledger from history.jsonl (or any jsonl of messages).

Parses structured stock calls by HariSeldon and chinchillagrilla:
  entries  "Long $RBLX $50.70 - 1,000 Shares", "short RKLB $44.92"
  exits    "Exit $RBLX with $1.02 profit per share", "cover RKLB $45.78",
           "exit CIFR $6.27", "TP $162.64", "scratch this at $36.60"
An exit with no ticker closes that author's most recent open stock call.
Option, spread and futures posts are counted but not priced.

  ledger.py                 parse only, write ledger.json and print a summary
  ledger.py --ibkr          also check each entry price against IBKR daily bars
                            and mark open calls at the latest close (read-only)
"""
import os
import json
import re
import subprocess
import sys
from collections import defaultdict

BASE = os.path.expanduser("~/.discord-watch")
SRC = f"{BASE}/history.jsonl"
OUT = f"{BASE}/ledger.json"
IBKR_READ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "legacy", "clientportal", "ibkr_read.py")
AUTHORS = {"*HariSeldon*", "chinchillagrilla"}

T = r"\$?([A-Z]{1,5})\b"
P = r"\$?(\d+(?:,\d{3})*(?:\.\d+)?)"
OPTION = re.compile(r"\b(calls?|puts?|CDS|PDS|PCS|CCS|lottos?|contracts?|/ES|spread)\b", re.I)
ENTRY = re.compile(rf"^\s*\\?(long|short)\s+{T}\s*(?:@|at|-)?\s*{P}", re.I)
SHARES = re.compile(r"(\d[\d,]*)\s*shares", re.I)
# exit verbs, optionally followed by "my" / ticker / "short" / "long" / "at|for|@"
VERB = (r"(?:exit(?:ed)?|out(?: of)?|tp|take profit|took profit|cover(?:ed)?|scratch(?:ed)?(?: this)?|"
        r"got out|ate the loss(?: here)?|take the loss|took the loss|stopped out|closed?|sold)")
EXIT_HEAD = re.compile(rf"(?<![a-z]){VERB}\b(?:\s+my)?(?:\s+\$?(?P<tick>(?-i:[A-Z]{{1,5}}))\b)?", re.I)
OPT_EXIT = re.compile(r"per contract|lotto|\bCDS\b|\bPDS\b|\bPCS\b|\bCCS\b|contracts?|/ES|\d\s*%|sold (?:the )?(?:calls|puts)", re.I)
PNL = re.compile(r"\$?(?P<v>\d*\.\d+|\d+)\s*(?:per share\s*)?(?:profit|gain|loss)|"
                 r"(?:profit|loss) of \$?(?P<v2>\d*\.\d+|\d+)", re.I)
PX = re.compile(r"(?:@|at|for|\s)\s*\$(?P<p>\d+(?:,\d{3})*(?:\.\d+)?)|@\s*(?P<p2>\d+(?:\.\d+)?)")
BARE_DAYS = 5


def num(s):
    return float(s.replace(",", ""))


def parse(rows):
    calls, opens, skipped = [], defaultdict(list), defaultdict(int)
    for r in rows:
        a, text = r["author"], r["content"].strip()
        if a not in AUTHORS or (a == "*HariSeldon*" and r["channel"] != "#live-trades"):
            continue
        for part in re.split(r"\n+|\s\|\s", text):
            part = part.strip()
            if not part:
                continue
            m = ENTRY.search(part)
            if m and not OPTION.search(part):
                c = {"author": a, "ticker": m.group(2).upper(), "side": m.group(1).lower(),
                     "entry": num(m.group(3)), "entry_ts": r["ts"], "text": part[:120]}
                s = SHARES.search(part)
                if s:
                    c["shares"] = int(s.group(1).replace(",", ""))
                calls.append(c)
                opens[a].append(c)
                continue
            if m or (OPT_EXIT.search(part) and "per share" not in part.lower()):
                if re.search(r"\b(long|short|sold|bought|exit)\b", part, re.I):
                    skipped[a] += 1
                continue
            _try_exit(a, part, r["ts"], opens[a])
    return calls, skipped


def _try_exit(author, part, ts, open_list):
    head = EXIT_HEAD.search(part)
    if not head:
        return
    tick = head.group("tick")
    tick = tick.upper() if tick and tick.upper() not in {"I", "A", "AT", "MY", "TP"} else None
    rest = part[head.start():]
    low = rest.lower()
    pnl = px = None
    pm = PNL.search(rest)
    if pm:
        pnl = float(pm.group("v") or pm.group("v2"))
        if "loss" in pm.group(0).lower():
            pnl = -pnl
    elif "breakeven" in low or "break even" in low:
        pnl = 0.0
    else:
        xm = PX.search(rest)
        if xm:
            px = num(xm.group("p") or xm.group("p2"))
    unpriced = pnl is None and px is None
    if unpriced and not (tick and re.search(r"loss|exit|out|cover", low)):
        return  # an exit verb with no price, P&L or ticker is chatter
    c = _close(open_list, tick, None if tick else (ts, px))
    if not c:
        return
    c["exit_ts"], c["exit_text"] = ts, part[:120]
    if pnl is not None:
        c["reported_pnl_per_share"] = pnl
    elif px is not None:
        c["exit"] = px
        sign = 1 if c["side"] == "long" else -1
        c["pnl_per_share"] = round(sign * (px - c["entry"]), 2)
    else:
        c["closed_unpriced"] = True


def _close(open_list, ticker, bare=None):
    """bare=(ts, price): an exit with no ticker closes the most recent open
    call from the last BARE_DAYS days whose entry is within 15% of the price."""
    import datetime as dt
    for i in range(len(open_list) - 1, -1, -1):
        c = open_list[i]
        if bare:
            ts, px = bare
            age = dt.datetime.fromisoformat(ts) - dt.datetime.fromisoformat(c["entry_ts"])
            if age.days > BARE_DAYS or px is None or abs(px - c["entry"]) > 0.15 * c["entry"]:
                continue
        elif ticker is not None and c["ticker"] != ticker:
            continue
        return open_list.pop(i)
    return None


def ibkr(cmd, *args):
    out = subprocess.run([sys.executable, IBKR_READ, cmd, *args], capture_output=True, text=True, timeout=120)
    data = json.loads(out.stdout or "null")
    if out.returncode or (isinstance(data, dict) and "error" in data):
        raise RuntimeError(data.get("error") if isinstance(data, dict) else out.stderr)
    return data


def check_ibkr(calls):
    ibkr("status")
    bars = {}
    for t in sorted({c["ticker"] for c in calls}):
        try:
            hits = ibkr("conid", t)
            conid = str(hits[0]["contracts"][0]["conid"]) if isinstance(hits, list) else str(hits["conid"])
            data = ibkr("history", conid, "1y", "1d")
            bars[t] = {b["t"]: b for b in data.get("data", [])}
        except Exception as exc:  # one bad ticker should not stop the run
            print("ibkr skip", t, exc)
    import datetime as dt
    for c in calls:
        series = bars.get(c["ticker"])
        if not series:
            continue
        day = dt.datetime.fromisoformat(c["entry_ts"]).date()
        ordered = sorted(series.items())
        same = [b for ts, b in ordered if dt.datetime.utcfromtimestamp(ts / 1000).date() == day]
        if same:
            b = same[0]
            c["entry_in_day_range"] = b["l"] <= c["entry"] <= b["h"]
            c["day_low_high"] = [b["l"], b["h"]]
        if "exit" not in c and "reported_pnl_per_share" not in c:
            last = ordered[-1][1]["c"]
            sign = 1 if c["side"] == "long" else -1
            c["mark"], c["mark_pnl_per_share"] = last, round(sign * (last - c["entry"]), 2)


def summary(calls, skipped):
    per = defaultdict(lambda: {"calls": 0, "closed": 0, "wins": 0, "pct": [], "open": 0, "bad_px": 0})
    for c in calls:
        p = per[c["author"]]
        p["calls"] += 1
        pnl = c.get("pnl_per_share", c.get("reported_pnl_per_share"))
        if pnl is None:
            p["open"] += 1
        else:
            c["pct"] = round(100 * pnl / c["entry"], 2)
            p["closed"] += 1
            p["wins"] += pnl > 0
            p["pct"].append(c["pct"])
        if c.get("entry_in_day_range") is False:
            p["bad_px"] += 1
    for a, p in per.items():
        wr = p["wins"] / p["closed"] if p["closed"] else 0
        avg = sum(p["pct"]) / len(p["pct"]) if p["pct"] else 0
        print(f"{a}: {p['calls']} stock calls, {p['closed']} closed, win rate {wr:.0%}, "
              f"avg return {avg:+.2f}% per trade, open/unmatched {p['open']}, "
              f"entries outside day range {p['bad_px']}, option/futures posts not priced {skipped[a]}")


def main():
    rows = [json.loads(l) for l in open(SRC)]
    rows.sort(key=lambda r: r["ts"])
    calls, skipped = parse(rows)
    if "--ibkr" in sys.argv:
        try:
            check_ibkr(calls)
        except Exception as exc:
            print("IBKR check skipped:", exc)
    with open(OUT, "w") as f:
        json.dump(calls, f, indent=1)
    summary(calls, skipped)


if __name__ == "__main__":
    main()
