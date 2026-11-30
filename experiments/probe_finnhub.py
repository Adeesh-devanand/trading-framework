import os
import json, time, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

KEY = open(os.path.expanduser("~/.trading-desk-secrets/finnhub.key")).read().strip()


def fh(path, **p):
    p["token"] = KEY
    url = f"https://finnhub.io/api/v1/{path}?" + urllib.parse.urlencode(p)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, json.loads(r.read().decode()), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:150], dict(e.headers)


def ts(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")


# company-news depth: one week windows going back
for sym in ("AAPL", "TSLA"):
    for frm, to in [("2026-11-20", "2026-11-27"), ("2026-05-01", "2026-05-07"), ("2025-12-01", "2025-12-07"),
                    ("2025-11-01", "2025-11-07"), ("2025-06-01", "2025-06-07"), ("2024-06-01", "2024-06-07")]:
        code, d, h = fh("company-news", symbol=sym, **{"from": frm, "to": to})
        if code != 200:
            print(sym, frm, "HTTP", code, d); continue
        dts = sorted(x["datetime"] for x in d) if d else []
        srcs = {}
        for x in d:
            srcs[x.get("source")] = srcs.get(x.get("source"), 0) + 1
        print(sym, frm, to, "n=", len(d), "span=", (ts(dts[0]), ts(dts[-1])) if dts else None,
              "top sources=", sorted(srcs.items(), key=lambda kv: -kv[1])[:4],
              "ratelimit-remaining=", h.get("X-Ratelimit-Remaining") or h.get("x-ratelimit-remaining"))
        time.sleep(1.2)

# what does one item look like (fields only), and do datetimes have minute precision
code, d, _ = fh("company-news", symbol="AAPL", **{"from": "2026-11-25", "to": "2026-11-27"})
if code == 200 and d:
    print("fields:", sorted(d[0].keys()))
    mins = [datetime.fromtimestamp(x["datetime"], timezone.utc).strftime("%H:%M:%S") for x in d[:8]]
    print("sample times:", mins)
    print("sample:", {k: d[0][k] for k in ("source", "headline", "related", "category")})

# general market news: is there any history?
code, d, _ = fh("news", category="general")
print("general news", code, len(d) if isinstance(d, list) else d,
      (ts(min(x["datetime"] for x in d)), ts(max(x["datetime"] for x in d))) if code == 200 and d else "")
code, d, _ = fh("news", category="general", minId=0)
# premium-gated endpoints the backtest might want
for path, p in [("stock/candle", {"symbol": "AAPL", "resolution": "1", "from": 1764000000, "to": 1764086400}),
                ("press-releases", {"symbol": "AAPL"}),
                ("calendar/economic", {}),
                ("stock/upgrade-downgrade", {"symbol": "AAPL"}),
                ("news-sentiment", {"symbol": "AAPL"})]:
    code, d, _ = fh(path, **p)
    print(path, "HTTP", code, (str(d)[:100] if code != 200 else "ok"))
    time.sleep(1.2)
