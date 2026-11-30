import json, time, urllib.request, urllib.parse, urllib.error, gzip
from collections import Counter

import os
UA = {"User-Agent": os.environ.get("SEC_USER_AGENT", "trading-framework contact@example.com"), "Accept-Encoding": "gzip"}


def get(url, raw=False, hdr=UA):
    req = urllib.request.Request(url, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            b = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                b = gzip.decompress(b)
            return r.status, (b.decode("utf-8", "replace") if raw else json.loads(b.decode()))
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200]
    except Exception as e:
        return -1, str(e)[:200]


print("=== SEC")
c, d = get("https://data.sec.gov/submissions/CIK0000320193.json")
rec = d["filings"]["recent"]
print("AAPL submissions:", c, "recent n=", len(rec["form"]), "fields:", [k for k in rec.keys()][:16])
for i in range(5):
    print("  ", rec["form"][i], rec["filingDate"][i], rec["acceptanceDateTime"][i], rec.get("items", [""] * 5)[i])
print("  oldest in 'recent':", rec["filingDate"][-1], "extra files:", [f["name"] for f in d["filings"].get("files", [])][:3])
time.sleep(0.3)
c, t = get("https://www.sec.gov/Archives/edgar/daily-index/2025/QTR4/", raw=True)
print("daily index 2025Q4:", c, "len", len(t) if c == 200 else t)
time.sleep(0.3)
c, t = get("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=10&output=atom", raw=True)
print("live 8-K atom feed:", c, "entries", t.count("<entry>") if c == 200 else t)
time.sleep(0.3)
c, d = get("https://efts.sec.gov/LATEST/search-index?q=%22guidance%22&forms=8-K&dateRange=custom&startdt=2025-01-02&enddt=2025-01-03")
print("full-text search:", c, (d.get("hits", {}).get("total") if isinstance(d, dict) else d))
# 8-K timing vs market hours for a sample company (acceptance time ET)
times = [a for f, a in zip(rec["form"], rec["acceptanceDateTime"]) if f == "8-K"][:12]
print("AAPL 8-K acceptance times (UTC):", [a[5:16] for a in times])

print("=== GDELT DOC API")
for start, end in [("20261120000000", "20261127000000"), ("20260801000000", "20260807000000"),
                   ("20250601000000", "20250607000000")]:
    q = urllib.parse.urlencode({"query": '"Apple" sourcelang:english', "mode": "artlist", "maxrecords": 250,
                                "format": "json", "startdatetime": start, "enddatetime": end})
    c, d = get("https://api.gdeltproject.org/api/v2/doc/doc?" + q, hdr={"User-Agent": UA["User-Agent"]})
    if c == 200 and isinstance(d, dict):
        arts = d.get("articles", [])
        doms = Counter(a.get("domain") for a in arts)
        print(start[:8], "n=", len(arts), "seendate range:",
              (min(a["seendate"] for a in arts), max(a["seendate"] for a in arts)) if arts else None,
              "top domains:", doms.most_common(5))
        if arts:
            print("   sample titles:", [a["title"][:70] for a in arts[:4]])
    else:
        print(start[:8], "HTTP", c, str(d)[:200])
    time.sleep(6)
c, t = get("http://data.gdeltproject.org/gdeltv2/masterfilelist.txt", raw=True, hdr={"User-Agent": UA["User-Agent"]}) if False else (None, None)
req = urllib.request.Request("http://data.gdeltproject.org/gdeltv2/lastupdate.txt", headers={"User-Agent": UA["User-Agent"]})
try:
    print("GDELT raw lastupdate:", urllib.request.urlopen(req, timeout=30).read().decode()[:300])
except Exception as e:
    print("GDELT raw:", e)

print("=== ApeWisdom")
c, d = get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1", hdr={"User-Agent": UA["User-Agent"]})
print("current:", c, "keys", list(d.keys()) if isinstance(d, dict) else d, "count", d.get("count") if isinstance(d, dict) else "")
for path in ["https://apewisdom.io/api/v1.0/filter/all-stocks/page/1?date=2026-06-01",
             "https://apewisdom.io/api/v1.0/history/AAPL", "https://apewisdom.io/api/v1.0/ticker/AAPL/history"]:
    c, d = get(path, hdr={"User-Agent": UA["User-Agent"]})
    print(path.split("v1.0/")[1], c, str(d)[:120])
    time.sleep(1)
