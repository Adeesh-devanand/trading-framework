import json, time, urllib.request, urllib.parse
from datetime import datetime, timezone

B = "http://127.0.0.1:5001/history"
CASES = [("756733", "1d", "1min"), ("756733", "1w", "10min"), ("756733", "1m", "1h"),
         ("756733", "3y", "1d"), ("756733", "15y", "1w"), ("756733", "1d", "5s")]
for conid, period, bar in CASES:
    url = B + "?" + urllib.parse.urlencode({"conid": conid, "period": period, "bar": bar})
    try:
        with urllib.request.urlopen(url, timeout=90) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        print(period, bar, "HTTP", e.code, e.read().decode()[:200]); continue
    data = d.get("data") or []
    f = lambda t: datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
    print(period, bar, "n=", len(data), "first=", f(data[0]["t"]) if data else None,
          "last=", f(data[-1]["t"]) if data else None, "mdAvail=", d.get("mdAvailability"),
          "outsideRth=", d.get("outsideRth"), "barLength=", d.get("barLength"),
          "err=", d.get("error"))
    time.sleep(2)
