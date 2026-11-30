#!/usr/bin/env python3
"""Read-only IBKR data broker on trading-box, backed by IB Gateway over the TWS API.

Serves plain JSON on 127.0.0.1:5001 (this host only). GET only; there is no order path in this file.
It connects with readonly=True and its own client id, and refuses every data request unless all
accounts the gateway manages are paper (DU...) accounts.

  GET /status                                  connection state, server time, paper-only flag
  GET /accounts                                managed account ids
  GET /positions?account=                      positions with market value and P&L
  GET /summary?account=                        account summary tags (NetLiquidation, cash, ...)
  GET /conid?symbol=AAPL                       stock contracts for a ticker
  GET /snapshot?conids=265598,756733           quote snapshot (delayed when there is no live data)
  GET /history?conid=&duration=1 Y&bar=1 day&end=&what=TRADES&rth=true

Runs as a single-threaded loop, so requests are served one at a time and ib_async stays on one thread.
"""
import json
import math
import os
import re
import sys
import time
from collections import deque
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from ib_async import IB, Contract, Stock

HOST, PORT = "127.0.0.1", int(os.environ.get("BROKER_PORT", "5001"))
GW_HOST, GW_PORT = "127.0.0.1", int(os.environ.get("IB_PORT", "4002"))
CLIENT_ID = int(os.environ.get("IB_CLIENT_ID", "41"))
MAX_BARS = 2000
BAR_SIZES = {"1 secs", "5 secs", "10 secs", "15 secs", "30 secs", "1 min", "2 mins", "3 mins", "5 mins",
             "10 mins", "15 mins", "20 mins", "30 mins", "1 hour", "2 hours", "3 hours", "4 hours",
             "8 hours", "1 day", "1 week", "1 month"}
WHAT = {"TRADES", "MIDPOINT", "BID", "ASK", "BID_ASK", "ADJUSTED_LAST"}

ib = IB()
_last_try = 0.0
_hist = deque()  # times of recent history requests


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _connect():
    global _last_try
    if ib.isConnected():
        return
    if time.time() - _last_try < 10:
        raise Fail(503, "IB Gateway is not connected; retrying every 10 s")
    _last_try = time.time()
    try:
        ib.connect(GW_HOST, GW_PORT, clientId=CLIENT_ID, readonly=True, timeout=15)
        ib.reqMarketDataType(4)  # live if subscribed, otherwise delayed / delayed-frozen
    except Exception as exc:
        raise Fail(503, f"cannot reach IB Gateway on {GW_HOST}:{GW_PORT}: {type(exc).__name__}: {exc}")


def _paper():
    accts = ib.managedAccounts()
    if not accts or not all(a.startswith("DU") for a in accts):
        raise Fail(403, "refused: the gateway is not logged in to a paper-only account")
    return accts


def _arg(q, key, pattern, default=None):
    v = q.get(key, [default])[0]
    if v is None:
        raise Fail(400, f"missing {key}")
    if not re.fullmatch(pattern, v):
        raise Fail(400, f"bad {key}")
    return v


def _account(q):
    accts = _paper()
    a = q.get("account", [None])[0]
    if a is None:
        return accts[0]
    if a not in accts:
        raise Fail(400, "unknown account")
    return a


def _num(x):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def c_status(q):
    try:
        _connect()
    except Fail as f:
        return {"connected": False, "detail": str(f)}
    accts = ib.managedAccounts()
    return {"connected": True, "server_time": ib.reqCurrentTime().isoformat(), "client_id": CLIENT_ID,
            "paper_only": bool(accts) and all(a.startswith("DU") for a in accts), "accounts": len(accts)}


def c_accounts(q):
    _connect()
    return [{"id": a, "type": "paper"} for a in _paper()]


def c_positions(q):
    _connect()
    acct = _account(q)
    items = ib.portfolio(acct)
    if items:
        return [{"symbol": p.contract.symbol, "conid": p.contract.conId, "secType": p.contract.secType,
                 "currency": p.contract.currency, "position": p.position, "avgCost": _num(p.averageCost),
                 "marketPrice": _num(p.marketPrice), "marketValue": _num(p.marketValue),
                 "unrealizedPNL": _num(p.unrealizedPNL), "realizedPNL": _num(p.realizedPNL)} for p in items]
    return [{"symbol": p.contract.symbol, "conid": p.contract.conId, "secType": p.contract.secType,
             "currency": p.contract.currency, "position": p.position, "avgCost": _num(p.avgCost)}
            for p in ib.positions(acct)]


def c_summary(q):
    _connect()
    acct = _account(q)
    return {v.tag: {"value": v.value, "currency": v.currency}
            for v in ib.accountSummary(acct) if v.currency not in ("BASE",)}


def c_conid(q):
    _connect()
    _paper()
    sym = _arg(q, "symbol", r"[A-Za-z][A-Za-z0-9.\-]{0,9}").upper()
    out = []
    for d in ib.reqContractDetails(Stock(sym, "SMART")):
        c = d.contract
        out.append({"conid": c.conId, "symbol": c.symbol, "primaryExchange": c.primaryExchange,
                    "currency": c.currency, "name": d.longName, "isUS": c.currency == "USD"})
    return out


def c_snapshot(q):
    _connect()
    _paper()
    ids = _arg(q, "conids", r"\d{1,12}(,\d{1,12}){0,19}").split(",")
    contracts = [Contract(conId=int(i)) for i in ids]
    contracts = [c for c in ib.qualifyContracts(*contracts) if c]
    out = []
    for t in ib.reqTickers(*contracts):
        out.append({"conid": t.contract.conId, "symbol": t.contract.symbol, "last": _num(t.last),
                    "bid": _num(t.bid), "ask": _num(t.ask), "open": _num(t.open), "high": _num(t.high),
                    "low": _num(t.low), "close": _num(t.close), "volume": _num(t.volume),
                    "marketDataType": t.marketDataType,
                    "time": t.time.isoformat() if t.time else None})
    return out


def _pace():
    now = time.time()
    while _hist and now - _hist[0] > 600:
        _hist.popleft()
    if len(_hist) >= 50:  # stay under IBKR's 60 requests per 10 minutes
        time.sleep(600 - (now - _hist[0]) + 1)
    _hist.append(time.time())


def _ms(d):
    if isinstance(d, datetime):
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return int(d.timestamp() * 1000)
    if isinstance(d, date):
        return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)
    return None


def c_history(q):
    _connect()
    _paper()
    conid = int(_arg(q, "conid", r"\d{1,12}"))
    duration = _arg(q, "duration", r"\d{1,4} [SDWMY]", "1 Y")
    bar = _arg(q, "bar", r"[0-9a-z ]{3,10}", "1 day")
    if bar not in BAR_SIZES:
        raise Fail(400, f"bar must be one of {sorted(BAR_SIZES)}")
    end = _arg(q, "end", r"(\d{8}-\d{2}:\d{2}:\d{2})?", "")
    what = _arg(q, "what", r"[A-Z_]{3,13}", "TRADES")
    if what not in WHAT:
        raise Fail(400, f"what must be one of {sorted(WHAT)}")
    rth = _arg(q, "rth", r"true|false", "true") == "true"
    contract = ib.qualifyContracts(Contract(conId=conid))
    if not contract or not contract[0]:
        raise Fail(404, "unknown conid")
    _pace()
    bars = ib.reqHistoricalData(contract[0], endDateTime=end, durationStr=duration, barSizeSetting=bar,
                                whatToShow=what, useRTH=rth, formatDate=2, timeout=120)
    rows = [{"t": _ms(b.date), "date": str(b.date), "o": b.open, "h": b.high, "l": b.low, "c": b.close,
             "v": _num(b.volume)} for b in bars]
    return {"conid": conid, "symbol": contract[0].symbol, "bar": bar, "duration": duration,
            "count": len(rows), "truncated": len(rows) > MAX_BARS, "bars": rows[-MAX_BARS:]}


ROUTES = {"status": c_status, "accounts": c_accounts, "positions": c_positions, "summary": c_summary,
          "conid": c_conid, "snapshot": c_snapshot, "history": c_history}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        fn = ROUTES.get(url.path.strip("/"))
        if fn is None:
            return self._send(404, {"error": "unknown endpoint", "endpoints": sorted(ROUTES)})
        try:
            self._send(200, fn(parse_qs(url.query)))
        except Fail as f:
            self._send(f.code, {"error": str(f)})
        except Exception as exc:  # noqa: BLE001
            self._send(502, {"error": f"{type(exc).__name__}: {str(exc)[:300]}"})

    def _refuse(self):
        self._send(405, {"error": "read-only broker: GET only"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _refuse

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), fmt % args))


def main():
    srv = HTTPServer((HOST, PORT), Handler)
    srv.timeout = 1.0
    print(f"ibkr-data broker on {HOST}:{PORT}, gateway {GW_HOST}:{GW_PORT}, client id {CLIENT_ID}", flush=True)
    while True:
        srv.handle_request()
        if ib.isConnected():
            ib.sleep(0)  # let ib_async process incoming messages between requests


if __name__ == "__main__":
    main()
