import json, urllib.parse, urllib.request, urllib.error

B = "http://127.0.0.1:5001"


def get(path, **q):
    url = f"{B}/get?" + urllib.parse.urlencode({"path": path, **q})
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, "body": e.read().decode()[:300]}


def post(path, body=None):
    req = urllib.request.Request(f"{B}/request", data=json.dumps({"method": "POST", "path": path, "body": body}).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, "body": e.read().decode()[:300]}


s = get("/iserver/secdef/search", symbol="AAPL")
if isinstance(s, dict) and "HTTP" in s:
    print("GET secdef/search failed, trying POST", s)
    s = post("/iserver/secdef/search", {"symbol": "AAPL", "name": False})
stk = [x for x in s if str(x.get("conid")) == "265598"] or s[:1]
print("search keys:", sorted(stk[0].keys()))
opt = [sec for sec in stk[0].get("sections", []) if sec.get("secType") == "OPT"]
print("OPT section:", opt[0] if opt else None)
months = opt[0]["months"].split(";") if opt else []
month = months[1] if len(months) > 1 else months[0]
print("months:", months[:6], "using", month)
st = get("/iserver/secdef/strikes", conid="265598", sectype="OPT", month=month)
calls = st.get("call", []) if isinstance(st, dict) else []
print("strikes:", len(calls), calls[len(calls)//2 - 3: len(calls)//2 + 3] if calls else st)
k = calls[len(calls) // 2]
info = get("/iserver/secdef/info", conid="265598", sectype="OPT", month=month, strike=str(k), right="C")
print("secdef/info:", json.dumps(info[:2] if isinstance(info, list) else info)[:900])
oc = info[0]["conid"] if isinstance(info, list) and info else None
ci = get(f"/iserver/contract/{oc}/info")
print("contract info keys:", sorted(ci.keys()) if isinstance(ci, dict) else ci)
print("contract info:", {k2: ci.get(k2) for k2 in ("instrument_type", "secType", "currency", "multiplier", "right", "strike",
                                                   "maturity_date", "expiry_full", "underlying_con_id", "symbol", "local_symbol")})
print("positions sample keys:", end=" ")
accts = get("/portfolio/accounts")
acct = accts[0]["accountId"]
pos = get(f"/portfolio/{acct}/positions/0")
print(acct, "positions:", len(pos) if isinstance(pos, list) else pos)
