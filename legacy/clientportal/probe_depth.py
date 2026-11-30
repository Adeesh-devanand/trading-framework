#!/usr/bin/env python3
"""Measure how far back IBKR serves 1-minute and 5-second bars, through the broker.

Run after update-broker.sh:  python3 /home/ec2-user/workplace/ibkr-gateway/probe_depth.py
About 12 history requests; the broker paces them.
"""
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

B = "http://127.0.0.1:5001/history"
SPY = "756733"


def bars(period, bar, end, outside="false"):
    q = {"conid": SPY, "period": period, "bar": bar, "startTime": end.strftime("%Y%m%d-%H:%M:%S"),
         "outsideRth": outside}
    try:
        with urllib.request.urlopen(B + "?" + urllib.parse.urlencode(q), timeout=180) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code} {e.read().decode()[:160]}"
    data = d.get("data") or []
    if not data:
        return 0, d.get("error") or "no bars"
    f = lambda t: datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return len(data), f"{f(data[0]['t'])} -> {f(data[-1]['t'])}"


def weekday_close(days_back):
    d = datetime.now(timezone.utc).replace(hour=20, minute=0, second=0, microsecond=0) - timedelta(days=days_back)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


print("1-minute bars, one regular session ending 20:00 UTC")
for months in (3, 6, 9, 12, 24, 48):
    print(f"  {months:>2} months back:", *bars("1d", "1min", weekday_close(months * 30)))
print("1-minute bars with outsideRth=true, 6 months back (expect up to 960):",
      *bars("1d", "1min", weekday_close(180).replace(hour=23, minute=59), "true"))
print("5-second bars, one hour ending 15:30 UTC")
for months in (1, 5, 7):
    end = weekday_close(months * 30).replace(hour=15, minute=30)
    print(f"  {months} months back:", *bars("3600S", "5S", end))
