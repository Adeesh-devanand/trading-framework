"""Check the combo (conidex) and single-option order formats against real IBKR with
what-if requests on the paper account. What-if never places an order."""
import json, urllib.parse, urllib.request, urllib.error

B = "http://127.0.0.1:5001"


def get(path, **q):
    with urllib.request.urlopen(f"{B}/get?" + urllib.parse.urlencode({"path": path, **q}), timeout=120) as r:
        return json.loads(r.read().decode())


def post(path, body):
    req = urllib.request.Request(f"{B}/request", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"method": "POST", "path": path, "body": body}).encode())
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:600]


acct = get("/portfolio/accounts")[0]["accountId"]
assert acct.startswith("DU"), acct
get("/iserver/accounts")
legs = {}
for k in ("310", "315"):
    info = get("/iserver/secdef/info", conid="265598", sectype="OPT", month="DEC26", strike=k, right="C")
    legs[k] = next(i["conid"] for i in info if i["maturityDate"] == "20261218")
print("AAPL Dec 18 '26 calls:", legs)
c, d = post(f"/iserver/account/{acct}/orders/whatif", {"orders": [
    {"conid": legs["310"], "side": "BUY", "quantity": 1, "orderType": "LMT", "price": 1.00, "tif": "DAY"}]})
print("single option whatif:", c, json.dumps(d)[:500])
c, d = post(f"/iserver/account/{acct}/orders/whatif", {"orders": [
    {"conidex": "28812380;;;%s/1,%s/-1" % (legs["310"], legs["315"]), "side": "BUY", "quantity": 1,
     "orderType": "LMT", "price": 1.00, "tif": "DAY"}]})
print("debit spread whatif:", c, json.dumps(d)[:700])
