import os
import json, time, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

KEY = open(os.path.expanduser("~/.trading-desk-secrets/finnhub.key")).read().strip()


def fh(path, **p):
    p["token"] = KEY
    try:
        with urllib.request.urlopen(f"https://finnhub.io/api/v1/{path}?" + urllib.parse.urlencode(p), timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:120]


# Truncation check: the 7-day window returned 248 items starting 11-23. Ask for 11-20..11-21 alone.
for frm, to in [("2026-11-20", "2026-11-20"), ("2026-11-21", "2026-11-21"), ("2026-11-24", "2026-11-24")]:
    c, d = fh("company-news", symbol="AAPL", **{"from": frm, "to": to})
    print("AAPL day", frm, "n=", len(d) if c == 200 else (c, d))
    time.sleep(1.1)
# Duplicate headlines across sources in one day
c, d = fh("company-news", symbol="AAPL", **{"from": "2026-11-24", "to": "2026-11-24"})
if c == 200:
    heads = [x["headline"].strip().lower() for x in d]
    print("unique headlines", len(set(heads)), "of", len(heads))
    rel = sum(1 for x in d if "apple" in (x["headline"] + x["summary"]).lower() or "aapl" in (x["headline"] + x["summary"]).lower())
    print("mention Apple/AAPL in headline or summary:", rel, "of", len(d))
time.sleep(1.1)
c, d = fh("calendar/earnings", symbol="AAPL", **{"from": "2026-01-01", "to": "2026-06-30"})
print("past earnings calendar:", c, [(e.get("date"), e.get("hour"), e.get("epsEstimate"), e.get("epsActual")) for e in d.get("earningsCalendar", [])] if c == 200 else d)
time.sleep(1.1)
c, d = fh("stock/earnings", symbol="AAPL")
print("earnings surprises:", c, len(d) if c == 200 else d, [x["period"] for x in d][:8] if c == 200 else "")
time.sleep(1.1)
c, d = fh("stock/recommendation", symbol="AAPL")
print("recommendation trends:", c, len(d) if c == 200 else d, (d[-1]["period"], d[0]["period"]) if c == 200 and d else "")
time.sleep(1.1)
c, d = fh("stock/insider-transactions", symbol="AAPL")
if c == 200:
    data = d.get("data", [])
    print("insider tx:", len(data), "fields", sorted(data[0].keys()) if data else None,
          "date range", (min(x["filingDate"] for x in data), max(x["filingDate"] for x in data)) if data else None)
