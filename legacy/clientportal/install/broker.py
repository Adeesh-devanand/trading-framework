#!/usr/bin/env python3
"""Data broker for the IBKR Client Portal Gateway.

Runs as the dedicated user `ibkrro`. The firewall rules in guard.sh let only this
user (and root, for the SSM login port-forward) open connections to the gateway,
so this process is the main path to IBKR for everything else on the box.

It listens on 127.0.0.1:5001 and answers JSON. It also keeps the gateway session
alive by calling /tickle every 55 seconds.

Commands (GET unless noted):
  status, init, accounts, positions, summary, conid, snapshot   fixed shortcuts
  history   OHLCV bars: conid, period, bar, plus optional startTime
            (YYYYMMDD-hh:mm:ss UTC), direction (-1 or 1), outsideRth (true/false),
            exchange and source (Last, Bid_Ask, Midpoint). Second bars use the S
            unit, e.g. bar=5S.
  get       generic GET pass-through: /get?path=/iserver/...&other=params
  request   POST only, JSON body {"method": "POST"|"PUT"|"DELETE", "path": "/...",
            "body": {...}}. Generic pass-through for every other Web API call,
            orders included, with no size caps. Refused unless every account the
            gateway reports is a paper account (id starts with DU), so it switches
            itself off if the gateway is ever logged into a live account. Also
            refused while /etc/ibkr-trade/HALT exists. Every call is logged as one
            JSON line to the systemd journal (journalctl -u ibkr-ro-broker).

Every call to /iserver/marketdata/history, from any command, is paced to stay under
IBKR's documented limit of 50 per minute, with at most 5 in flight.
"""

import collections
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The environment overrides exist only so the broker can be tested against a stub.
_UPSTREAM = os.environ.get("IBKR_BROKER_UPSTREAM", "https://127.0.0.1:5000/v1/api")
_PORT = int(os.environ.get("IBKR_BROKER_PORT", "5001"))
LISTEN = ("127.0.0.1", _PORT)
ALLOWED_HOSTS = {f"127.0.0.1:{_PORT}", f"localhost:{_PORT}"}

_CTX = ssl.create_default_context()
_CTX.check_hostname = False   # the gateway uses a self-signed cert on loopback only
_CTX.verify_mode = ssl.CERT_NONE

ACCOUNT = re.compile(r"[A-Za-z0-9]{1,20}")
CONID = re.compile(r"\d{1,12}")
CONIDS = re.compile(r"\d{1,12}(,\d{1,12}){0,19}")
SYMBOL = re.compile(r"[A-Za-z0-9.\-]{1,12}")
PERIOD = re.compile(r"\d{1,5}(S|min|h|d|w|m|y)")
BAR = re.compile(r"\d{1,3}(S|min|h|d|w|m)")
START_TIME = re.compile(r"\d{8}-\d{2}:\d{2}:\d{2}")
DIRECTION = re.compile(r"-1|1")
BOOL = re.compile(r"true|false")
EXCHANGE = re.compile(r"[A-Za-z0-9.]{1,16}")
SOURCE = re.compile(r"Last|Bid_Ask|Midpoint")
API_PATH = re.compile(r"/[A-Za-z0-9_\-./{}]{1,300}")
METHODS = {"POST", "PUT", "DELETE"}

SNAPSHOT_FIELDS = {
    "31": "last", "84": "bid", "86": "ask", "82": "change", "83": "change_pct",
    "87": "volume", "7295": "open", "70": "high", "71": "low", "7741": "prior_close",
    "55": "symbol", "88": "bid_size", "85": "ask_size", "6509": "md_availability",
    # options (empty for stocks)
    "7308": "delta", "7309": "gamma", "7310": "theta", "7311": "vega", "7633": "implied_vol_pct",
    "7638": "open_interest", "7089": "option_volume",
}
HALT_FILE = os.environ.get("IBKR_BROKER_HALT", "/etc/ibkr-trade/HALT")   # the trade broker's kill switch

# ---------------------------------------------------------------- history pacing

HISTORY_PER_MIN = 45          # IBKR allows 50; keep a margin for other gateway users
HISTORY_IN_FLIGHT = 5
_hist_slots = threading.BoundedSemaphore(HISTORY_IN_FLIGHT)
_hist_times = collections.deque()
_hist_lock = threading.Lock()


def _wait_history_slot():
    while True:
        with _hist_lock:
            now = time.monotonic()
            while _hist_times and now - _hist_times[0] >= 60:
                _hist_times.popleft()
            if len(_hist_times) < HISTORY_PER_MIN:
                _hist_times.append(now)
                return
            delay = 60 - (now - _hist_times[0]) + 0.05
        time.sleep(delay)


def _is_history(path):
    return path.split("?", 1)[0].rstrip("/") in ("/iserver/marketdata/history", "/hmds/history")


# ---------------------------------------------------------------- upstream

def _upstream(method, path, body=None, timeout=20):
    if _is_history(path):
        _wait_history_slot()
        with _hist_slots:
            return _call(method, path, body, max(timeout, 60))
    return _call(method, path, body, timeout)


def _call(method, path, body, timeout):
    data, headers = None, {"User-Agent": "ibkr-broker/2.0"}
    if method in METHODS and (body is not None or method == "POST"):
        data = json.dumps(body if body is not None else {}).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_UPSTREAM + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, context=_CTX, timeout=timeout) as resp:
        raw = resp.read().decode() or "null"
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:2000]}


def _arg(q, key, pattern, default=None):
    value = q.get(key, default)
    if value is None or not pattern.fullmatch(value):
        raise ValueError(f"missing or invalid '{key}'")
    return value


def _opt(q, key, pattern):
    return _arg(q, key, pattern) if key in q else None


def _account(q):
    if "account" in q:
        return _arg(q, "account", ACCOUNT)
    accts = _upstream("GET", "/portfolio/accounts")
    if not accts:
        raise RuntimeError("no accounts returned; the gateway is probably not logged in")
    return accts[0]["accountId"]


class NotPaper(Exception):
    pass


_paper = {"ok": None, "at": 0.0}


def _require_paper():
    """Every account the gateway reports must be paper (DU...). Cached for 60 s."""
    if _paper["ok"] and time.monotonic() - _paper["at"] < 60:
        return
    accts = _upstream("GET", "/portfolio/accounts") or []
    ids = [str(a.get("accountId") or a.get("id") or "") for a in accts if isinstance(a, dict)]
    ok = bool(ids) and all(i.upper().startswith("DU") for i in ids)
    _paper.update(ok=ok, at=time.monotonic())
    if not ok:
        raise NotPaper(f"pass-through requests are paper-only; gateway accounts: {ids or 'none'}")


# ---------------------------------------------------------------- commands

def c_status(q):
    return _upstream("POST", "/iserver/auth/status")


def c_init(q):
    return _upstream("POST", "/iserver/auth/ssodh/init", {"publish": True, "compete": True})


def c_accounts(q):
    return _upstream("GET", "/portfolio/accounts")


def c_positions(q):
    return _upstream("GET", f"/portfolio/{_account(q)}/positions/0")


def c_summary(q):
    return _upstream("GET", f"/portfolio/{_account(q)}/summary")


def c_conid(q):
    sym = _arg(q, "symbol", SYMBOL).upper()
    return _upstream("GET", "/trsrv/stocks?" + urllib.parse.urlencode({"symbols": sym}))


def c_snapshot(q):
    conids = _arg(q, "conids", CONIDS)
    path = "/iserver/marketdata/snapshot?" + urllib.parse.urlencode(
        {"conids": conids, "fields": ",".join(SNAPSHOT_FIELDS)})
    rows = _upstream("GET", path)
    for _ in range(3):  # first call only subscribes; fields arrive on a later call
        if rows and all("31" in r or "84" in r for r in rows):
            break
        time.sleep(1.5)
        rows = _upstream("GET", path)
    out = []
    for r in rows or []:
        item = {"conid": r.get("conid")}
        for k, name in SNAPSHOT_FIELDS.items():
            if k in r:
                item[name] = r[k]
        out.append(item)
    return out


def c_history(q):
    q = dict(q)
    for key in ("period", "bar"):   # accept 5s as well as the documented 5S
        if key in q and q[key].endswith("s") and not q[key].endswith("secs"):
            q[key] = q[key][:-1] + "S"
    params = {
        "conid": _arg(q, "conid", CONID),
        "period": _arg(q, "period", PERIOD, "1y"),
        "bar": _arg(q, "bar", BAR, "1d"),
    }
    for key, pattern in (("startTime", START_TIME), ("direction", DIRECTION), ("outsideRth", BOOL),
                         ("exchange", EXCHANGE), ("source", SOURCE)):
        value = _opt(q, key, pattern)
        if value is not None:
            params[key] = value
    if "direction" in params and "startTime" not in params and params["direction"] == "1":
        raise ValueError("direction=1 needs startTime")
    return _upstream("GET", "/iserver/marketdata/history?" + urllib.parse.urlencode(params), timeout=60)


def c_get(q):
    q = dict(q)
    path = _arg(q, "path", API_PATH)
    if ".." in path:
        raise ValueError("invalid 'path'")
    q.pop("path")
    return _upstream("GET", path + ("?" + urllib.parse.urlencode(q) if q else ""), timeout=60)


def c_request(payload):
    if not isinstance(payload, dict):
        raise ValueError("body must be a JSON object")
    method = str(payload.get("method", "POST")).upper()
    path = str(payload.get("path", ""))
    if method not in METHODS:
        raise ValueError(f"method must be one of {sorted(METHODS)}; use /get for GET")
    if not API_PATH.fullmatch(path.split("?", 1)[0]) or ".." in path:
        raise ValueError("missing or invalid 'path'")
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": "request",
             "method": method, "path": path, "body": json.dumps(payload.get("body"))[:2000]}
    try:
        if os.path.exists(HALT_FILE):
            raise NotPaper("trading is halted (halt file present); pass-through requests are refused")
        _require_paper()
        result = _upstream(method, path, payload.get("body"), timeout=60)
        entry["outcome"] = "ok"
        entry["reply"] = json.dumps(result)[:2000]
        return result
    except NotPaper as e:
        entry["outcome"] = f"refused: {e}"
        raise
    except Exception as e:  # noqa: BLE001
        entry["outcome"] = f"error: {str(e)[:300]}"
        raise
    finally:
        # stdout goes to the systemd journal: journalctl -u ibkr-ro-broker | grep '"request"'
        print(json.dumps(entry), flush=True)


COMMANDS = {
    "status": c_status, "init": c_init, "accounts": c_accounts, "positions": c_positions,
    "summary": c_summary, "conid": c_conid, "snapshot": c_snapshot, "history": c_history,
    "get": c_get,
}
POST_COMMANDS = {"request": c_request}


class Handler(BaseHTTPRequestHandler):
    server_version = "ibkr-broker"

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _run(self, fn, arg):
        try:
            self._send(200, fn(arg))
        except ValueError as e:
            self._send(400, {"error": "bad argument", "detail": str(e)})
        except NotPaper as e:
            self._send(403, {"error": "refused", "detail": str(e)})
        except urllib.error.HTTPError as e:
            self._send(502, {"error": f"IBKR returned HTTP {e.code}",
                             "detail": e.read().decode(errors="replace")[:300]})
        except Exception as e:  # noqa: BLE001
            self._send(503, {"error": "IBKR unavailable", "detail": str(e)[:300]})

    def do_GET(self):
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            return self._send(403, {"error": "bad host"})
        url = urllib.parse.urlsplit(self.path)
        fn = COMMANDS.get(url.path.strip("/"))
        if fn is None:
            return self._send(404, {"error": "unknown command",
                                    "commands": sorted(COMMANDS) + ["request (POST)"]})
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        self._run(fn, q)

    def do_POST(self):
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            return self._send(403, {"error": "bad host"})
        fn = POST_COMMANDS.get(urllib.parse.urlsplit(self.path).path.strip("/"))
        if fn is None:
            return self._send(404, {"error": "unknown command", "post_commands": sorted(POST_COMMANDS)})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                return self._send(413, {"error": "body too large"})
            payload = json.loads(self.rfile.read(length).decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"error": "bad argument", "detail": "body is not valid JSON"})
        self._run(fn, payload)

    def _refuse(self):
        self._send(405, {"error": "use GET for commands, or POST /request for pass-through calls"})

    do_PUT = do_DELETE = do_PATCH = _refuse

    def log_message(self, fmt, *args):
        pass


def _keepalive():
    while True:
        try:
            _upstream("POST", "/tickle", timeout=10)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(55)


if __name__ == "__main__":
    threading.Thread(target=_keepalive, daemon=True).start()
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()
