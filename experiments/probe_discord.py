import os
import json, collections
from datetime import datetime

rows = []
for l in open(os.path.expanduser("~/.discord-watch/history.jsonl")):
    try:
        rows.append(json.loads(l))
    except ValueError:
        pass
print("rows", len(rows), "fields", sorted(set(k for r in rows[:200] for k in r)))
ids = [r["id"] for r in rows]
print("dupe ids", len(ids) - len(set(ids)))
by_ch = collections.Counter(r["channel"] for r in rows)
print("channels", by_ch.most_common())
by_month = collections.Counter(r["ts"][:7] for r in rows)
print("per month", sorted(by_month.items()))
for ch in by_ch:
    t = sorted(r["ts"] for r in rows if r["channel"] == ch)
    print(ch, t[0][:10], "->", t[-1][:10])
# weekday trading-hours coverage: days with zero messages on weekdays
days = collections.Counter(r["ts"][:10] for r in rows)
d0 = datetime.fromisoformat(min(days)).date()
import datetime as dt
zero = []
d = d0
end = datetime.fromisoformat(max(days)).date()
while d <= end:
    if d.weekday() < 5 and days.get(d.isoformat(), 0) == 0:
        zero.append(d.isoformat())
    d += dt.timedelta(days=1)
print("weekdays with zero messages:", len(zero), zero[:25])
att = sum(1 for r in rows if r.get("attachments"))
print("rows with attachments field:", att)
empty = sum(1 for r in rows if not (r.get("content") or "").strip())
print("empty-content rows (likely image-only):", empty)
authors = collections.Counter(r["author"] for r in rows)
print("top authors", authors.most_common(8))
