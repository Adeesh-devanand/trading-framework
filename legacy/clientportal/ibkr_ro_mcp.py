#!/usr/bin/env python3
"""ibkr-ro: a stdio MCP server exposing the IBKR data broker as tools.

Every tool talks to the broker on 127.0.0.1:5001. The fixed tools and ibkr_get are
GET-only reads. ibkr_request is a raw POST/PUT/DELETE pass-through, orders
included; the broker refuses it unless every gateway account is a paper account.
Agents that must stay read-only (ibkr-analyst) block ibkr_request in their gate.
Standard library only (no `mcp` package needed).
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BROKER = "http://127.0.0.1:5001"
PROTOCOL = "2025-06-18"

_ACCOUNT = {"account": {"type": "string",
                        "description": "Account id. Omit to use the first account."}}

TOOLS = [
    {"name": "ibkr_status", "cmd": "status",
     "description": "IBKR session status. Call this first; if authenticated is false, stop "
                    "and report that IBKR is not logged in.",
     "props": {}, "required": []},
    {"name": "ibkr_init", "cmd": "init",
     "description": "Start the market-data session. Call only if quotes or history come back "
                    "empty while status says authenticated.",
     "props": {}, "required": []},
    {"name": "ibkr_accounts", "cmd": "accounts",
     "description": "List the IBKR accounts (id, currency, account type).",
     "props": {}, "required": []},
    {"name": "ibkr_positions", "cmd": "positions",
     "description": "Open positions: symbol, quantity, average cost, market value, P&L.",
     "props": _ACCOUNT, "required": []},
    {"name": "ibkr_summary", "cmd": "summary",
     "description": "Account summary: net liquidation value, cash, buying power, margin.",
     "props": _ACCOUNT, "required": []},
    {"name": "ibkr_conid", "cmd": "conid",
     "description": "Look up IBKR contract ids for a stock ticker. Use the contract whose "
                    "isUS is true for US listings.",
     "props": {"symbol": {"type": "string", "description": "Ticker, e.g. AAPL"}},
     "required": ["symbol"]},
    {"name": "ibkr_snapshot", "cmd": "snapshot",
     "description": "Quote snapshot (last, bid, ask, change, volume, high, low, prior close). "
                    "A price prefixed with C is the previous close, not a live trade.",
     "props": {"conids": {"type": "string",
                          "description": "One contract id, or up to 20 comma-separated"}},
     "required": ["conids"]},
    {"name": "ibkr_history", "cmd": "history",
     "description": "OHLCV bars. Each bar has o, h, l, c, v and t (epoch milliseconds, UTC). "
                    "At most 1000 bars per call, so page through long ranges with startTime. "
                    "Bar units: S (seconds), min, h, d, w, m. Example pairs: period 1d with bar 1min "
                    "(960 bars with outsideRth=true), period 3600S with bar 5S, period 3y with bar 1d. "
                    "Bars of 30 seconds or less exist only for the last 6 months. The broker paces "
                    "history calls to IBKR's limit of 50 per minute, so a burst of calls waits.",
     "props": {"conid": {"type": "string", "description": "Contract id"},
               "period": {"type": "string",
                          "description": "Length of the window, e.g. 3600S, 1d, 1w, 1m, 1y (default 1y)"},
               "bar": {"type": "string", "description": "Bar size, e.g. 5S, 1min, 1h, 1d (default 1d)"},
               "startTime": {"type": "string",
                             "description": "Anchor in UTC, YYYYMMDD-hh:mm:ss. With the default "
                                            "direction -1 the window ends at this time."},
               "direction": {"type": "string", "enum": ["-1", "1"],
                             "description": "-1 (default): window ends at startTime. 1: window "
                                            "starts at startTime and runs forward (needs startTime)."},
               "outsideRth": {"type": "string", "enum": ["true", "false"],
                              "description": "Include pre-market and after-hours bars (default false)"},
               "exchange": {"type": "string", "description": "Exchange, default SMART"},
               "source": {"type": "string", "enum": ["Last", "Bid_Ask", "Midpoint"],
                          "description": "Trades (Last, default), bid/ask, or midpoint bars"}},
     "required": ["conid"]},
    {"name": "ibkr_get", "cmd": "get",
     "description": "Any GET endpoint of the IBKR Client Portal Web API, e.g. path "
                    "/iserver/secdef/info, /trsrv/secdef, /iserver/scanner/params, "
                    "/trsrv/stocks, /iserver/account/orders, /portfolio/{accountId}/ledger. "
                    "Paths are relative to /v1/api. History paths are paced like ibkr_history.",
     "props": {"path": {"type": "string", "description": "API path starting with /"},
               "params": {"type": "object", "description": "Query parameters as a flat object",
                          "additionalProperties": {"type": ["string", "number", "boolean"]}}},
     "required": ["path"], "read_only": True},
    {"name": "ibkr_request", "cmd": "request", "http": "POST",
     "description": "Any POST, PUT or DELETE endpoint of the IBKR Client Portal Web API, orders "
                    "included, e.g. POST /iserver/scanner/run or POST /iserver/account/{id}/orders. "
                    "This is a raw pass-through with no size caps. The broker refuses it unless "
                    "every account the gateway reports is a paper (DU...) account.",
     "props": {"method": {"type": "string", "enum": ["POST", "PUT", "DELETE"]},
               "path": {"type": "string", "description": "API path starting with /"},
               "body": {"type": "object", "description": "JSON body, if the endpoint takes one"}},
     "required": ["method", "path"], "read_only": False},
]
BY_NAME = {t["name"]: t for t in TOOLS}


def _broker(tool, args):
    args = args or {}
    try:
        if tool.get("http") == "POST":
            body = json.dumps({k: args[k] for k in ("method", "path", "body") if k in args}).encode()
            req = urllib.request.Request(f"{BROKER}/{tool['cmd']}", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        else:
            params = dict(args.pop("params", None) or {}) if tool["cmd"] == "get" else {}
            params.update(args)
            params = {k: (str(v).lower() if isinstance(v, bool) else str(v))
                      for k, v in params.items() if v not in (None, "")}
            req = urllib.request.Request(
                f"{BROKER}/{tool['cmd']}" + ("?" + urllib.parse.urlencode(params) if params else ""))
        with urllib.request.urlopen(req, timeout=180) as resp:
            return False, resp.read().decode()
    except urllib.error.HTTPError as e:
        return True, e.read().decode(errors="replace")[:1000]
    except (urllib.error.URLError, OSError) as e:
        return True, json.dumps({"error": "IBKR data service is not running", "detail": str(e)})


def _reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def handle(msg):
    method, msg_id = msg.get("method"), msg.get("id")
    if msg_id is None:
        return  # notification (e.g. notifications/initialized)
    if method == "initialize":
        _reply(msg_id, {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ibkr-ro", "version": "2.0"},
        })
    elif method == "ping":
        _reply(msg_id, {})
    elif method == "tools/list":
        _reply(msg_id, {"tools": [{
            "name": t["name"], "description": t["description"],
            "inputSchema": {"type": "object", "properties": t["props"],
                            "required": t["required"], "additionalProperties": False},
            "annotations": {"readOnlyHint": t.get("read_only", True),
                            "destructiveHint": not t.get("read_only", True)},
        } for t in TOOLS]})
    elif method == "tools/call":
        params = msg.get("params", {})
        tool = BY_NAME.get(params.get("name"))
        if tool is None:
            _reply(msg_id, error={"code": -32602, "message": "unknown tool"})
            return
        args = {k: v for k, v in (params.get("arguments") or {}).items() if k in tool["props"]}
        is_error, text = _broker(tool, args)
        _reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": is_error})
    else:
        _reply(msg_id, error={"code": -32601, "message": f"method not found: {method}"})


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            handle(msg)
        except Exception as e:  # noqa: BLE001
            if msg.get("id") is not None:
                _reply(msg["id"], error={"code": -32603, "message": str(e)[:300]})


if __name__ == "__main__":
    main()
