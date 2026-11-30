#!/usr/bin/env python3
"""ibkr-ro: stdio MCP server exposing the read-only broker (127.0.0.1:5001 on trading-box) as tools.

The ibkr-analyst agent on the KiroCrew box starts this over SSH with a key whose only allowed command
is this file, so the agent can reach these read tools and nothing else on trading-box.
Standard library only.
"""
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BROKER = "http://127.0.0.1:5001"
PROTOCOL = "2025-06-18"
_ACCOUNT = {"account": {"type": "string", "description": "Account id. Omit to use the first account."}}

TOOLS = [
    {"name": "ibkr_status", "cmd": "status",
     "description": "IB Gateway connection status. Call this first; if connected is false or paper_only "
                    "is false, stop and report it.", "props": {}, "required": []},
    {"name": "ibkr_accounts", "cmd": "accounts", "description": "List the paper account ids.",
     "props": {}, "required": []},
    {"name": "ibkr_positions", "cmd": "positions",
     "description": "Open positions: symbol, conid, quantity, average cost, market price and value, P&L.",
     "props": _ACCOUNT, "required": []},
    {"name": "ibkr_summary", "cmd": "summary",
     "description": "Account summary tags: NetLiquidation, TotalCashValue, BuyingPower, margin and more, "
                    "each with its currency.", "props": _ACCOUNT, "required": []},
    {"name": "ibkr_conid", "cmd": "conid",
     "description": "Stock contracts for a ticker. Use the one whose isUS is true for US listings.",
     "props": {"symbol": {"type": "string", "description": "Ticker, e.g. AAPL"}}, "required": ["symbol"]},
    {"name": "ibkr_snapshot", "cmd": "snapshot",
     "description": "Quote snapshot: last, bid, ask, open, high, low, close (previous close), volume. "
                    "marketDataType says what the numbers are: 1 live, 2 frozen, 3 delayed (15-20 min), "
                    "4 delayed-frozen (last values from the previous session).",
     "props": {"conids": {"type": "string", "description": "One contract id, or up to 20 comma-separated"}},
     "required": ["conids"]},
    {"name": "ibkr_history", "cmd": "history",
     "description": "OHLCV bars, oldest first. Each bar has t (epoch ms, UTC), date, o, h, l, c, v. "
                    "Returns at most 2000 bars (the newest). The broker paces requests under IBKR's "
                    "limit of 60 per 10 minutes, so a burst of calls waits.",
     "props": {"conid": {"type": "string", "description": "Contract id"},
               "duration": {"type": "string",
                            "description": "Window length: a number, a space and S, D, W, M or Y, "
                                           "e.g. '2 D', '6 M', '1 Y' (default '1 Y')"},
               "bar": {"type": "string",
                       "description": "Bar size, e.g. '1 min', '5 mins', '1 hour', '1 day' (default), '1 week'"},
               "end": {"type": "string",
                       "description": "Window end in UTC as YYYYMMDD-hh:mm:ss. Omit for now."},
               "what": {"type": "string", "enum": ["TRADES", "MIDPOINT", "BID", "ASK", "BID_ASK", "ADJUSTED_LAST"],
                        "description": "Bar source (default TRADES)"},
               "rth": {"type": "string", "enum": ["true", "false"],
                       "description": "Regular trading hours only (default true)"}},
     "required": ["conid"]},
]
BY_NAME = {t["name"]: t for t in TOOLS}


def _broker(tool, args):
    params = {k: str(v) for k, v in (args or {}).items() if v not in (None, "")}
    url = f"{BROKER}/{tool['cmd']}" + ("?" + urllib.parse.urlencode(params) if params else "")
    try:
        with urllib.request.urlopen(url, timeout=900) as resp:
            return False, resp.read().decode()
    except urllib.error.HTTPError as e:
        return True, e.read().decode(errors="replace")[:1000]
    except (urllib.error.URLError, OSError) as e:
        return True, json.dumps({"error": "IBKR read-only broker is not running", "detail": str(e)})


def _reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    out["error" if error is not None else "result"] = error if error is not None else result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def handle(msg):
    method, msg_id = msg.get("method"), msg.get("id")
    if msg_id is None:
        return
    if method == "initialize":
        _reply(msg_id, {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
                        "capabilities": {"tools": {}}, "serverInfo": {"name": "ibkr-ro", "version": "3.0-tws"}})
    elif method == "ping":
        _reply(msg_id, {})
    elif method == "tools/list":
        _reply(msg_id, {"tools": [{
            "name": t["name"], "description": t["description"],
            "inputSchema": {"type": "object", "properties": t["props"], "required": t["required"],
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": True, "destructiveHint": False}} for t in TOOLS]})
    elif method == "tools/call":
        p = msg.get("params", {})
        tool = BY_NAME.get(p.get("name"))
        if tool is None:
            return _reply(msg_id, error={"code": -32602, "message": "unknown tool"})
        args = {k: v for k, v in (p.get("arguments") or {}).items() if k in tool["props"]}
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
