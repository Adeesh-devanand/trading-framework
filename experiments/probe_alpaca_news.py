import os
import json, time, urllib.parse, urllib.request, urllib.error
from collections import Counter

cfg = json.load(open(os.path.expanduser("~/.trading-desk-secrets/alpaca.json")))
H = {"APCA-API-KEY-ID": cfg["key_id"].strip(), "APCA-API-SECRET-KEY": cfg["secret_key"].strip()}
D = "https://data.alpaca.markets/v1beta1/news"


def get(**p):
    req = urllib.request.Request(D + "?" + urllib.parse.urlencode(p), headers=H)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


# any symbol, by period: count and sources (one page of 50)
for s in ("2015-06-01", "2019-06-03", "2022-06-01", "2024-06-03", "2025-06-02", "2025-12-01", "2026-06-01", "2026-11-24"):
    c, d = get(start=f"{s}T13:00:00Z", end=f"{s}T21:00:00Z", limit=50)
    news = d.get("news", []) if c == 200 else []
    print("all", s, c, "n=", len(news), "more?", bool(d.get("next_page_token")) if c == 200 else d,
          Counter(n["source"] for n in news).most_common(3))
    time.sleep(0.35)
# AAPL by period
for s, e in (("2022-01-24", "2022-02-04"), ("2024-07-29", "2024-08-09"), ("2025-07-28", "2025-08-08"),
             ("2026-01-26", "2026-02-06"), ("2026-07-27", "2026-08-07"), ("2026-10-26", "2026-11-06")):
    c, d = get(symbols="AAPL", start=f"{s}T00:00:00Z", end=f"{e}T00:00:00Z", limit=50)
    news = d.get("news", []) if c == 200 else []
    print("AAPL", s, e, c, "n=", len(news), "more?", bool(d.get("next_page_token")) if c == 200 else d,
          Counter(n["source"] for n in news).most_common(3),
          (min(n["created_at"] for n in news), max(n["created_at"] for n in news)) if news else "")
    time.sleep(0.35)
# sort ascending to find the earliest item
c, d = get(start="2010-01-01T00:00:00Z", end="2026-11-28T00:00:00Z", limit=5, sort="asc")
print("earliest items:", c, [(n["created_at"], n["source"], n["headline"][:60]) for n in d.get("news", [])] if c == 200 else d)
c, d = get(symbols="AAPL", start="2010-01-01T00:00:00Z", end="2026-11-28T00:00:00Z", limit=5, sort="asc")
print("earliest AAPL:", c, [(n["created_at"], n["source"]) for n in d.get("news", [])] if c == 200 else d)
