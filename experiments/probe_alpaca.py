import os
import json, time, urllib.parse, urllib.request, urllib.error
from collections import Counter

cfg = json.load(open(os.path.expanduser("~/.trading-desk-secrets/alpaca.json")))
H = {"APCA-API-KEY-ID": cfg["key_id"].strip(), "APCA-API-SECRET-KEY": cfg["secret_key"].strip(),
     "User-Agent": "trading-desk research"}
ep = cfg.get("endpoint", "")
print("endpoint host:", urllib.parse.urlsplit(ep if "://" in ep else "https://" + ep).hostname)
D = "https://data.alpaca.markets"


def get(url, **p):
    url = url + ("?" + urllib.parse.urlencode(p) if p else "")
    req = urllib.request.Request(url, headers=H)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode()), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200], {}


# 1. bar depth, sip feed, one day per probe
for day in ("2016-01-04", "2020-03-16", "2024-06-03", "2026-06-01"):
    c, d, h = get(f"{D}/v2/stocks/bars", symbols="SPY", timeframe="1Min", feed="sip",
                  start=f"{day}T08:00:00Z", end=f"{day}T23:59:00Z", limit=10000)
    bars = d.get("bars", {}).get("SPY", []) if c == 200 else []
    print("SPY 1Min", day, "HTTP", c, "n=", len(bars), (bars[0]["t"], bars[-1]["t"]) if bars else d if c != 200 else "",
          "ratelimit", h.get("x-ratelimit-limit"), h.get("x-ratelimit-remaining"))
    time.sleep(0.4)

# 2. bars per call and paging, multi-symbol
c, d, h = get(f"{D}/v2/stocks/bars", symbols="SPY,QQQ,AAPL", timeframe="1Min", feed="sip",
              start="2026-06-01T08:00:00Z", end="2026-06-30T23:59:00Z", limit=10000)
if c == 200:
    print("3 symbols, June 2026, one call:", {k: len(v) for k, v in d["bars"].items()},
          "total", sum(len(v) for v in d["bars"].values()), "next_page_token?", bool(d.get("next_page_token")))
else:
    print("multi-symbol", c, d)

# 3. the 15-minute restriction on the free plan
c, d, _ = get(f"{D}/v2/stocks/bars", symbols="SPY", timeframe="1Min", feed="sip",
              start="2026-11-27T14:30:00Z", limit=5)
print("recent sip bars (market closed now, expect ok):", c, str(d)[:120])

# 4. split adjustment: NVDA split 10:1 on 2024-06-10
for adj in ("raw", "split"):
    c, d, _ = get(f"{D}/v2/stocks/bars", symbols="NVDA", timeframe="1Day", feed="sip",
                  start="2024-06-06T00:00:00Z", end="2024-06-12T00:00:00Z", adjustment=adj)
    print("NVDA adjustment", adj, c, [(b["t"][:10], b["c"]) for b in d.get("bars", {}).get("NVDA", [])] if c == 200 else d)
    time.sleep(0.4)

# 5. delisted tickers while they still traded
for sym, day in (("SIVB", "2023-03-01"), ("FRC", "2023-04-03"), ("TWTR", "2022-06-01"), ("BBBY", "2023-01-03")):
    c, d, _ = get(f"{D}/v2/stocks/bars", symbols=sym, timeframe="1Day", feed="sip",
                  start=f"{day}T00:00:00Z", end=f"{day}T23:59:00Z")
    bars = d.get("bars", {}).get(sym, []) if c == 200 and d.get("bars") else []
    print("delisted", sym, day, "HTTP", c, "bars", [(b["t"][:10], b["c"]) for b in bars] if bars else (d if c != 200 else "none"))
    time.sleep(0.4)

# 6. news depth, fields, volume
for sym, s, e in (("AAPL", "2015-01-05", "2015-01-10"), ("AAPL", "2019-06-03", "2019-06-08"),
                  ("AAPL", "2026-11-24", "2026-11-25"), ("TSLA", "2026-11-24", "2026-11-25")):
    c, d, _ = get(f"{D}/v1beta1/news", symbols=sym, start=f"{s}T00:00:00Z", end=f"{e}T00:00:00Z", limit=50)
    news = d.get("news", []) if c == 200 else []
    print("news", sym, s, "HTTP", c, "n=", len(news), "more?", bool(d.get("next_page_token")) if c == 200 else "",
          "sources", Counter(n.get("source") for n in news).most_common(3))
    if news and s == "2026-11-24":
        n = news[0]
        print("   fields:", sorted(n.keys()))
        print("   sample:", n["created_at"], n["updated_at"], n["headline"][:90], "symbols:", n["symbols"][:6])
    time.sleep(0.4)

# 7. all-market news volume for one day
c, d, _ = get(f"{D}/v1beta1/news", start="2026-11-24T00:00:00Z", end="2026-11-25T00:00:00Z", limit=50)
pages, total = 0, 0
while c == 200 and pages < 20:
    total += len(d.get("news", []))
    pages += 1
    tok = d.get("next_page_token")
    if not tok:
        break
    c, d, _ = get(f"{D}/v1beta1/news", start="2026-11-24T00:00:00Z", end="2026-11-25T00:00:00Z", limit=50, page_token=tok)
    time.sleep(0.35)
print("all news on 2026-11-24:", total, "items in", pages, "pages")

# 8. inactive assets from the trading API (point-in-time universe help)
base = ep if "://" in ep else "https://" + ep
base = base.rstrip("/")
if not base.endswith("/v2"):
    base += "/v2"
c, d, _ = get(f"{base}/assets", status="inactive", asset_class="us_equity")
print("inactive assets:", c, len(d) if isinstance(d, list) else d, [a["symbol"] for a in d[:8]] if isinstance(d, list) else "")
