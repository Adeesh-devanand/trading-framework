"""Tests for the reworked trade broker (options, debit spreads, per-bot caps), the trade MCP,
the trader gate, and the data broker's HALT and journal logging. All against a stub IBKR."""
import importlib.util, io, json, os, shutil, subprocess, sys, threading, time, urllib.request, urllib.error
from contextlib import redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

GW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "legacy", "clientportal")
SCR = os.path.expanduser("~/.kiro/crew/workspace/scratch/tb_test")
os.makedirs(SCR, exist_ok=True)
ETC, AUDIT = f"{SCR}/etc", f"{SCR}/orders.jsonl"
os.makedirs(ETC, exist_ok=True)
for p in (AUDIT, f"{ETC}/HALT"):
    if os.path.exists(p):
        os.remove(p)
shutil.copy(f"{GW}/install/limits.json", f"{ETC}/limits.json")
STUB, TB, RB = 5088, 5087, 5086

AAPL, MSFT = 265598, 272093


def opt(conid, und, strike, right, expiry="20261218", local=None):
    return {"instrument_type": "OPT", "currency": "USD", "underlying_con_id": und, "maturity_date": expiry,
            "right": "CALL" if right == "C" else "PUT", "strike": str(strike), "multiplier": "100",
            "symbol": "AAPL", "local_symbol": local or f"AAPL {expiry} {right}{strike}"}


INFO = {
    str(AAPL): {"instrument_type": "STK", "currency": "USD", "symbol": "AAPL"},
    "101": opt(101, AAPL, 300, "C"), "102": opt(102, AAPL, 305, "C"), "103": opt(103, AAPL, 310, "C"),
    "201": opt(201, AAPL, 300, "P"), "202": opt(202, AAPL, 305, "P"),
    "111": opt(111, AAPL, 300, "C", expiry="20270115"),
    "301": opt(301, MSFT, 300, "C"),
}
S = {"positions": [], "orders": [], "posted": [], "whatif": []}


class Stub(BaseHTTPRequestHandler):
    def _out(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p = urlsplit(self.path).path.replace("/v1/api", "")
        if p == "/portfolio/accounts":
            return self._out([{"accountId": "DU1", "type": "DEMO"}])
        if p == "/iserver/accounts":
            return self._out({"accounts": ["DU1"]})
        if p.startswith("/iserver/contract/") and p.endswith("/info"):
            return self._out(INFO.get(p.split("/")[3], {"error": "no such contract"}))
        if p == "/portfolio2/DU1/positions":
            return self._out(S["positions"])
        if p == "/iserver/account/orders":
            return self._out({"orders": S["orders"], "snapshot": True})
        if p.startswith("/iserver/marketdata/snapshot"):
            return self._out([{"31": "200"}])
        if p == "/portfolio/accounts" or p.startswith("/portfolio"):
            return self._out([])
        return self._out({"ok": True})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode() or "null") if n else None
        p = urlsplit(self.path).path.replace("/v1/api", "")
        if p.endswith("/orders/whatif"):
            S["whatif"].append(body); return self._out({"amount": {"commission": "1.0"}})
        if p.endswith("/orders"):
            S["posted"].append(body); return self._out([{"order_id": "9001", "order_status": "Submitted"}])
        if p == "/portfolio/accounts":
            return self._out([{"accountId": "DU1"}])
        return self._out({"ok": True})

    def log_message(self, *a): pass


srv = ThreadingHTTPServer(("127.0.0.1", STUB), Stub)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = dict(os.environ, IBKR_TRADE_UPSTREAM=f"http://127.0.0.1:{STUB}/v1/api", IBKR_TRADE_PORT=str(TB),
           IBKR_TRADE_ETC=ETC, IBKR_TRADE_AUDIT=AUDIT)
tb = subprocess.Popen([sys.executable, f"{GW}/install/trade_broker.py"], env=env)
renv = dict(os.environ, IBKR_BROKER_UPSTREAM=f"http://127.0.0.1:{STUB}/v1/api", IBKR_BROKER_PORT=str(RB),
            IBKR_BROKER_HALT=f"{ETC}/HALT")
rb = subprocess.Popen([sys.executable, f"{GW}/install/broker.py"], env=renv, stdout=subprocess.PIPE, text=True)
time.sleep(1.0)
fails = []


def call(port, cmd, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/{cmd}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else str(info)[:400])
    if not cond:
        fails.append(name)


def reset(positions=(), orders=()):
    S["positions"] = [{"conid": c, "position": q} for c, q in positions]
    S["orders"] = list(orders)
    S["posted"].clear()


R = {"reason": "test"}
try:
    # single options
    reset()
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "2", "price": "3.00", "bot": "intraday", **R})
    o = S["posted"][-1]["orders"][0] if S["posted"] else {}
    check("long call BUY ok", c == 200 and d.get("premium") == 600 and o.get("orderType") == "LMT", (c, d))
    check("order id carries bot name", str(o.get("cOID", "")).startswith("intraday-"), o)
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "2", "price": "6.00", "bot": "intraday", **R})
    check("bot premium cap ($1,200 > $1,000)", c == 409 and "premium" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "2", "price": "6.00", **R})
    check("same order without bot uses account cap ($2,000)", c == 200, (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "11", "price": "0.50", "bot": "intraday", **R})
    check("bot contract cap (11 > 10)", c == 409 and "contracts" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "SELL", "quantity": "1", "price": "3.00", **R})
    check("naked SELL refused", c == 409 and "short options" in d["detail"], (c, d))
    reset(positions=[(101, 2)])
    c, d = call(TB, "option", {"conid": "101", "side": "SELL", "quantity": "2", "price": "3.00", **R})
    check("SELL closing a long ok", c == 200, (c, d))
    reset(positions=[(101, 2)], orders=[{"conid": 101, "conidex": "101", "side": "SELL", "remainingQuantity": 1, "status": "Submitted"}])
    c, d = call(TB, "option", {"conid": "101", "side": "SELL", "quantity": "2", "price": "3.00", **R})
    check("SELL counting a working sell refused", c == 409, (c, d))
    c, d = call(TB, "option", {"conid": str(AAPL), "side": "BUY", "quantity": "1", "price": "3.00", **R})
    check("option order on a stock conid refused", c == 409 and "not an option" in d["detail"], (c, d))
    c, d = call(TB, "place", {"conid": "101", "side": "BUY", "quantity": "1", "order_type": "LMT", "price": "3", **R})
    check("stock order on an option conid refused", c == 409 and "only stocks" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "0", **R})
    check("zero price rejected", c == 400, (c, d))

    # debit spreads
    reset()
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "BUY", "quantity": "3", "price": "1.50", "bot": "swing", **R})
    o = S["posted"][-1]["orders"][0] if S["posted"] else {}
    check("bull call debit spread ok", c == 200 and d.get("premium") == 450 and o.get("conidex") == "28812380;;;101/1,102/-1"
          and o.get("side") == "BUY" and o.get("orderType") == "LMT", (c, d, o))
    c, d = call(TB, "spread", {"long_conid": "102", "short_conid": "101", "side": "BUY", "quantity": "1", "price": "1.50", **R})
    check("call credit spread refused", c == 409 and "credit" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "202", "short_conid": "201", "side": "BUY", "quantity": "1", "price": "2.00", **R})
    check("bear put debit spread ok", c == 200, (c, d))
    c, d = call(TB, "spread", {"long_conid": "201", "short_conid": "202", "side": "BUY", "quantity": "1", "price": "2.00", **R})
    check("put credit spread refused", c == 409 and "credit" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "111", "side": "BUY", "quantity": "1", "price": "1.00", **R})
    check("calendar spread refused", c == 409 and "expiry" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "301", "side": "BUY", "quantity": "1", "price": "1.00", **R})
    check("cross-underlying spread refused", c == 409 and "und" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "201", "side": "BUY", "quantity": "1", "price": "1.00", **R})
    check("call/put mix refused", c == 409 and "right" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "BUY", "quantity": "1", "price": "5.00", **R})
    check("price at width refused", c == 409 and "width" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "BUY", "quantity": "4", "price": "4.00", "bot": "intraday", **R})
    check("spread premium bot cap ($1,600 > $1,000)", c == 409 and "premium" in d["detail"], (c, d))
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "SELL", "quantity": "1", "price": "2.00", **R})
    check("closing a spread you don't hold refused", c == 409, (c, d))
    reset(positions=[(101, 1), (102, -1)])
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "SELL", "quantity": "1", "price": "2.00", **R})
    check("closing a held spread ok", c == 200 and S["posted"][-1]["orders"][0]["side"] == "SELL", (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "SELL", "quantity": "1", "price": "3.00", **R})
    check("selling the long leg alone refused", c == 409 and "short options" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "102", "side": "BUY", "quantity": "1", "price": "1.00", **R})
    check("buying back the short leg ok", c == 200, (c, d))
    reset(positions=[(101, 1), (103, -1)])
    c, d = call(TB, "option", {"conid": "102", "side": "SELL", "quantity": "1", "price": "1.00", **R})
    check("sell with no long at that strike refused", c == 409, (c, d))
    reset(positions=[(101, 2), (102, -1)])
    c, d = call(TB, "option", {"conid": "101", "side": "SELL", "quantity": "1", "price": "3.00", **R})
    check("sell the spare long while the spread stays covered ok", c == 200, (c, d))
    reset(positions=[(101, 1), (102, -1)],
          orders=[{"conidex": "28812380;;;101/1,102/-1", "conid": 28812380, "side": "SELL", "remainingQuantity": 1, "status": "Submitted"}])
    c, d = call(TB, "spread", {"long_conid": "101", "short_conid": "102", "side": "SELL", "quantity": "1", "price": "2.00", **R})
    check("second close of the same spread refused (working close counted)", c == 409, (c, d))

    # per-bot counts and unknown bots
    reset(orders=[{"conid": 101, "side": "BUY", "remainingQuantity": 1, "status": "Submitted", "order_ref": f"intraday-{i}"} for i in range(10)])
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", "bot": "intraday", **R})
    check("bot open-order cap (10)", c == 409 and "open-order cap" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", "bot": "swing", **R})
    check("other bot unaffected", c == 200, (c, d))
    reset()
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", "bot": "portfolio", **R})
    check("unknown bot refused", c == 409 and "unknown bot" in d["detail"], (c, d))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", "bot": "Bad Name", **R})
    check("bad bot name rejected", c == 400, (c, d))
    lim = json.load(open(f"{ETC}/limits.json"))
    lim["bots"]["swing"]["max_orders_per_day"] = 2
    json.dump(lim, open(f"{ETC}/limits.json", "w"))
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", "bot": "swing", **R})
    check("bot daily cap from audit log (swing already sent 2)", c == 409 and "daily cap" in d["detail"], (c, d))
    c, d = call(TB, "limits")
    check("limits shows per-bot counts", c == 200 and d.get("submitted_today_by_bot", {}).get("swing") == 2, d)

    # stocks with bots, and the halt switch
    reset()
    c, d = call(TB, "place", {"conid": str(AAPL), "side": "BUY", "quantity": "100", "order_type": "LMT", "price": "200", "bot": "intraday", **R})
    check("stock bot notional cap ($20,000 > $10,000)", c == 409 and "notional" in d["detail"], (c, d))
    c, d = call(TB, "place", {"conid": str(AAPL), "side": "BUY", "quantity": "100", "order_type": "LMT", "price": "200", **R})
    check("stock without bot uses account cap", c == 200, (c, d))
    c, d = call(TB, "bracket", {"conid": str(AAPL), "side": "BUY", "quantity": "10", "entry_price": "200",
                                "stop_price": "190", "target_price": "220", "bot": "intraday", **R})
    check("bracket with bot ok", c == 200 and all(o["cOID"].startswith("intraday-") for o in S["posted"][-1]["orders"]), (c, d))
    c, d = call(TB, "preview", {"long_conid": "101", "short_conid": "102", "side": "BUY", "quantity": "1", "price": "1.5"})
    check("spread preview hits whatif", c == 200 and S["whatif"][-1]["orders"][0]["conidex"] == "28812380;;;101/1,102/-1", (c, d))
    c, d = call(TB, "preview", {"conid": "101", "side": "BUY", "quantity": "1", "price": "2.5"})
    check("option preview ok", c == 200 and S["whatif"][-1]["orders"][0]["orderType"] == "LMT", (c, d))
    open(f"{ETC}/HALT", "w").close()
    c, d = call(TB, "option", {"conid": "101", "side": "BUY", "quantity": "1", "price": "1.00", **R})
    check("HALT stops option orders", c == 409 and "halted" in d["detail"], (c, d))

    # data broker /request honours HALT, logs to stdout
    c, d = call(RB, "request", {"method": "POST", "path": "/iserver/account/DU1/orders", "body": {"orders": []}})
    check("data broker /request refused while HALT exists", c == 403 and "halted" in d["detail"], (c, d))
    os.remove(f"{ETC}/HALT")
    c, d = call(RB, "request", {"method": "POST", "path": "/iserver/scanner/run", "body": {"type": "X"}})
    check("data broker /request ok without HALT", c == 200, (c, d))
finally:
    tb.terminate(); rb.terminate()
    out = rb.communicate(timeout=5)[0]
logs = [json.loads(l) for l in out.splitlines() if l.startswith("{")]
check("journal lines for both /request calls", len(logs) == 2 and logs[0]["outcome"].startswith("refused")
      and logs[1]["outcome"] == "ok", logs)

# trade MCP and gate
spec = importlib.util.spec_from_file_location("tmcp", f"{GW}/ibkr_trade_mcp.py")
tmcp = importlib.util.module_from_spec(spec); spec.loader.exec_module(tmcp)
buf = io.StringIO()
with redirect_stdout(buf):
    tmcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
tools = {t["name"]: t for t in json.loads(buf.getvalue())["result"]["tools"]}
check("trade MCP has option and spread tools", {"ibkr_option_order", "ibkr_spread_order"} <= set(tools)
      and "bot" in tools["ibkr_place_order"]["inputSchema"]["properties"], list(tools))
spec = importlib.util.spec_from_file_location("tgate", f"{GW}/install/trader_gate.py")
tgate = importlib.util.module_from_spec(spec); spec.loader.exec_module(tgate)
tgate.LOG = f"{SCR}/gate.log"
for name, want in (("ibkr-trade/ibkr_option_order", 0), ("ibkr-trade/ibkr_spread_order", 0), ("ibkr-ro/ibkr_get", 0),
                   ("ibkr-ro/ibkr_request", 2), ("shell", 2)):
    sys.stdin = io.StringIO(json.dumps({"tool_name": name}))
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        rc = tgate.main()
    check(f"trader gate {name} -> {want}", rc == want, rc)
check("paper-trader spec is valid JSON", bool(json.load(open(f"{GW}/install/ibkr-paper-trader.json"))["prompt"]))
print("\nFAILURES:", fails if fails else "none")
srv.shutdown()
