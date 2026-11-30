"""Tests for the updated broker and MCP server against a stub IBKR upstream."""
import importlib.util, io, json, os, subprocess, sys, threading, time, urllib.request, urllib.error
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

GW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "legacy", "clientportal")
STUB_PORT, BROKER_PORT = 5098, 5097
SEEN = []
STATE = {"accounts": [{"accountId": "U1234567"}]}   # start as a LIVE account


class Stub(BaseHTTPRequestHandler):
    def _go(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else None
        u = urlsplit(self.path)
        SEEN.append({"method": method, "path": u.path, "q": {k: v[0] for k, v in parse_qs(u.query).items()},
                     "body": json.loads(body) if body else None})
        if u.path.endswith("/portfolio/accounts"):
            out = STATE["accounts"]
        else:
            out = {"ok": True, "path": u.path}
        b = json.dumps(out).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self): self._go("GET")
    def do_POST(self): self._go("POST")
    def do_DELETE(self): self._go("DELETE")
    def do_PUT(self): self._go("PUT")
    def log_message(self, *a): pass


srv = ThreadingHTTPServer(("127.0.0.1", STUB_PORT), Stub)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = dict(os.environ, IBKR_BROKER_UPSTREAM=f"http://127.0.0.1:{STUB_PORT}/v1/api", IBKR_BROKER_PORT=str(BROKER_PORT))
proc = subprocess.Popen([sys.executable, f"{GW}/install/broker.py"], env=env)
time.sleep(1.0)
B = f"http://127.0.0.1:{BROKER_PORT}"
fails = []


def call(path, data=None):
    req = urllib.request.Request(B + path, data=json.dumps(data).encode() if data is not None else None,
                                 method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
    if not cond:
        fails.append(name)


try:
    # 1. history forwards the new parameters, and 5s becomes 5S
    SEEN.clear()
    c, d = call("/history?conid=756733&period=3600S&bar=5s&startTime=20260601-15:00:00&direction=-1&outsideRth=true&source=Midpoint")
    h = [s for s in SEEN if s["path"].endswith("/marketdata/history")]
    check("history 200", c == 200, (c, d))
    check("history params forwarded", h and h[-1]["q"] == {"conid": "756733", "period": "3600S", "bar": "5S",
                                                         "startTime": "20260601-15:00:00", "direction": "-1",
                                                         "outsideRth": "true", "source": "Midpoint"}, h)
    # 2. old-style call still works with the old defaults
    SEEN.clear()
    c, d = call("/history?conid=756733")
    check("history defaults", c == 200 and SEEN[-1]["q"] == {"conid": "756733", "period": "1y", "bar": "1d"}, SEEN)
    # 3. bad inputs are refused before reaching IBKR
    for bad in ("startTime=2026-06-01", "direction=2", "outsideRth=yes", "source=Bogus", "bar=5x"):
        SEEN.clear()
        c, d = call(f"/history?conid=1&{bad}")
        check(f"history rejects {bad}", c == 400 and not SEEN, (c, d, SEEN))
    c, d = call("/history?conid=1&direction=1")
    check("direction=1 needs startTime", c == 400, (c, d))
    # 4. generic GET pass-through
    SEEN.clear()
    c, d = call("/get?path=/iserver/secdef/info&conid=265598&sectype=STK")
    check("get forwards path and query", c == 200 and SEEN[-1]["path"] == "/v1/api/iserver/secdef/info"
          and SEEN[-1]["q"] == {"conid": "265598", "sectype": "STK"} and SEEN[-1]["method"] == "GET", SEEN)
    for bad in ("/get?path=/../etc", "/get?path=iserver", "/get"):
        c, d = call(bad)
        check(f"get rejects {bad}", c == 400, (c, d))
    # 5. POST pass-through is refused while a live account is present
    SEEN.clear()
    c, d = call("/request", {"method": "POST", "path": "/iserver/account/U1234567/orders", "body": {"orders": []}})
    check("request refused on live", c == 403 and not any(s["path"].endswith("/orders") for s in SEEN), (c, d))
    STATE["accounts"] = [{"accountId": "DU1234567"}, {"accountId": "U7654321"}]
    c, d = call("/request", {"method": "POST", "path": "/iserver/scanner/run", "body": {}})
    check("request refused on mixed paper+live", c == 403, (c, d))
    # 6. POST pass-through works on paper, for POST and DELETE
    STATE["accounts"] = [{"accountId": "DU1234567"}]
    SEEN.clear()
    c, d = call("/request", {"method": "POST", "path": "/iserver/scanner/run", "body": {"type": "TOP_PERC_GAIN"}})
    check("request POST on paper", c == 200 and SEEN[-1]["method"] == "POST"
          and SEEN[-1]["body"] == {"type": "TOP_PERC_GAIN"}, (c, d, SEEN))
    SEEN.clear()
    c, d = call("/request", {"method": "DELETE", "path": "/iserver/account/DU1234567/order/123"})
    check("request DELETE on paper", c == 200 and SEEN[-1]["method"] == "DELETE", (c, d, SEEN))
    c, d = call("/request", {"method": "GET", "path": "/x"})
    check("request rejects GET", c == 400, (c, d))
    # 7. existing commands unchanged
    c, d = call("/accounts")
    check("accounts shortcut", c == 200 and d == [{"accountId": "DU1234567"}], (c, d))
    c, d = call("/nope")
    check("unknown command 404", c == 404, (c, d))
finally:
    proc.terminate()

# 8. pacing: a fake clock, limit patched to 3 per minute
spec = importlib.util.spec_from_file_location("brk", f"{GW}/install/broker.py")
brk = importlib.util.module_from_spec(spec); spec.loader.exec_module(brk)
clock = {"t": 1000.0}
brk.time.monotonic = lambda: clock["t"]
slept = []
brk.time.sleep = lambda s: (slept.append(s), clock.__setitem__("t", clock["t"] + s))
brk.HISTORY_PER_MIN = 3
for _ in range(5):
    brk._wait_history_slot()
check("pacing: 5 calls at 3/min wait about 60 s", len(slept) >= 1 and 59 < sum(slept) < 62, slept)
check("history paths detected", brk._is_history("/iserver/marketdata/history?conid=1") and brk._is_history("/hmds/history")
      and not brk._is_history("/iserver/secdef/info"))

# 9. MCP server: tool list and argument mapping, against a recording fake broker
spec = importlib.util.spec_from_file_location("mcp", f"{GW}/ibkr_ro_mcp.py")
mcp = importlib.util.module_from_spec(spec); spec.loader.exec_module(mcp)
sent = []


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): pass


def fake_urlopen(req, timeout=None):
    sent.append((req.get_method(), req.full_url, req.data.decode() if req.data else None))
    return FakeResp(b'{"ok": true}')


mcp.urllib.request.urlopen = fake_urlopen
buf = io.StringIO()
with redirect_stdout(buf):
    mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ibkr_history", "arguments": {
        "conid": "756733", "period": "1d", "bar": "1min", "startTime": "20260601-20:00:00", "outsideRth": "true"}}})
    mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ibkr_get", "arguments": {
        "path": "/iserver/secdef/info", "params": {"conid": 265598, "sectype": "STK"}}}})
    mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "ibkr_request", "arguments": {
        "method": "POST", "path": "/iserver/scanner/run", "body": {"type": "TOP_PERC_GAIN"}}}})
lines = [json.loads(l) for l in buf.getvalue().splitlines()]
tools = {t["name"]: t for t in lines[0]["result"]["tools"]}
check("mcp lists 10 tools", len(tools) == 10 and {"ibkr_get", "ibkr_request"} <= set(tools), list(tools))
check("mcp marks request destructive", tools["ibkr_request"]["annotations"] == {"readOnlyHint": False, "destructiveHint": True})
check("mcp marks get read-only", tools["ibkr_get"]["annotations"]["readOnlyHint"] is True)
check("mcp history url", sent[0][0] == "GET" and "startTime=20260601-20%3A00%3A00" in sent[0][1] and "outsideRth=true" in sent[0][1], sent[0])
check("mcp get url", sent[1][1].startswith("http://127.0.0.1:5001/get?") and "path=%2Fiserver%2Fsecdef%2Finfo" in sent[1][1]
      and "conid=265598" in sent[1][1], sent[1])
check("mcp request body", sent[2][0] == "POST" and sent[2][1].endswith("/request")
      and json.loads(sent[2][2]) == {"method": "POST", "path": "/iserver/scanner/run", "body": {"type": "TOP_PERC_GAIN"}}, sent[2])
check("mcp calls ok", all(not l["result"]["isError"] for l in lines[1:]), lines[1:])

# 10. analyst gate: get allowed, request blocked (log redirected so the real audit log stays clean)
spec = importlib.util.spec_from_file_location("gate", f"{GW}/install/analyst_gate.py")
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
gate.LOG = os.path.expanduser("~/.kiro/crew/workspace/scratch/gate-test.log")
for name, want in (("ibkr-ro/ibkr_get", 0), ("ibkr_history", 0), ("ibkr-ro/ibkr_request", 2), ("ibkr_place_order", 2)):
    sys.stdin = io.StringIO(json.dumps({"tool_name": name}))
    with redirect_stdout(io.StringIO()):
        import contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            rc = gate.main()
    check(f"analyst gate {name} -> {want}", rc == want, rc)

print("\nFAILURES:", fails if fails else "none")
srv.shutdown()
