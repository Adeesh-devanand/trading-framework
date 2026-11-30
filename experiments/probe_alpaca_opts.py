import os
import json, urllib.request, urllib.parse

cfg = json.load(open(os.path.expanduser("~/.trading-desk-secrets/alpaca.json")))
H = {"APCA-API-KEY-ID": cfg["key_id"], "APCA-API-SECRET-KEY": cfg["secret_key"]}
BASE = "https://data.alpaca.markets/v1beta1/options"


def get(path, **params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=H)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


cases = [
    # (label, symbol, start, end)
    ("SPY expired 2026-06-18 600C, day before expiry", "SPY260618C00600000", "2026-06-17T13:30:00Z", "2026-06-17T20:00:00Z"),
    ("AAPL expired 2026-07-17 210C", "AAPL260717C00210000", "2026-07-10T13:30:00Z", "2026-07-10T20:00:00Z"),
    ("SPY expired 2024-03-15 510C (near start of history)", "SPY240315C00510000", "2024-03-14T13:30:00Z", "2024-03-14T20:00:00Z"),
    ("SPY 2023 contract (before Feb 2024)", "SPY231215C00460000", "2023-12-14T13:30:00Z", "2023-12-14T20:00:00Z"),
    ("Illiquid: AAPL 2026-07-17 300C", "AAPL260717C00300000", "2026-07-10T13:30:00Z", "2026-07-10T20:00:00Z"),
]
for label, sym, s, e in cases:
    for feed in ("default",):
        st, body = get("/bars", symbols=sym, timeframe="1Min", start=s, end=e, limit=10000)
        if st == 200:
            bars = body.get("bars", {}).get(sym, [])
            first = bars[0] if bars else None
            print(f"{label} | feed={feed} | {st} | {len(bars)} 1-min bars | first={first}")
        else:
            print(f"{label} | feed={feed} | {st} | {body}")

st, body = get("/trades", symbols="SPY260618C00600000", start="2026-06-17T14:00:00Z", end="2026-06-17T14:05:00Z", limit=5)
print("historical trades:", st, str(body)[:300])
st, body = get("/quotes", symbols="SPY260618C00600000", start="2026-06-17T14:00:00Z", end="2026-06-17T14:05:00Z", limit=5)
print("historical quotes:", st, str(body)[:300])
