import json, urllib.parse, urllib.request
from datetime import datetime, timezone

B = "http://127.0.0.1:5001/history"
for period, bar, start in [("3600S", "5S", "20261030-15:30:00"), ("1h", "5S", "20261030-15:30:00"),
                           ("3600S", "5S", None), ("1d", "1min", "20261030-21:01:00")]:
    q = {"conid": "756733", "period": period, "bar": bar}
    if start:
        q["startTime"] = start
    try:
        with urllib.request.urlopen(B + "?" + urllib.parse.urlencode(q), timeout=180) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        print(period, bar, start, "HTTP", e.code, e.read().decode()[:200]); continue
    data = d.get("data") or []
    ts = [x["t"] for x in data]
    deltas = sorted(set((b - a) // 1000 for a, b in zip(ts, ts[1:])))[:6]
    f = lambda t: datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%m-%d %H:%M:%S")
    print(period, bar, start, "n=", len(data), "barLength=", d.get("barLength"), "timePeriod=", d.get("timePeriod"),
          "startTime=", d.get("startTime"), "deltas(s)=", deltas,
          "span=", (f(ts[0]), f(ts[-1])) if ts else None, "err=", d.get("error"))
