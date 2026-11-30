#!/usr/bin/env python3
"""ibkr-trade: stdio MCP server exposing the paper-only trade broker (127.0.0.1:5002).

Every limit is enforced by the broker, not here. This file only forwards the
fixed set of commands. Standard library only.
"""

import json
import sys
import urllib.error
import urllib.request

BROKER = "http://127.0.0.1:5002"
PROTOCOL = "2025-06-18"
S = lambda d: {"type": "string", "description": d}
REASON = {"reason": S("Short note on why: the rule ids that fired and the setup. Stored in the audit log.")}
BOT = {"bot": S("Which bot is trading, e.g. intraday or swing. The bot's own caps apply and its order "
                "ids carry its name. Call ibkr_limits for the known bots.")}

TOOLS = [
    {"name": "ibkr_place_order", "cmd": "place", "method": "POST", "write": True,
     "description": "Place one PAPER stock order (DAY, regular hours). order_type MKT, LMT, STP "
                    "(price = stop trigger) or STP_LMT (price = stop trigger, limit_price = limit). "
                    "The broker refuses it if it breaks a limit; call ibkr_limits to see them. "
                    "For options use ibkr_option_order or ibkr_spread_order.",
     "props": {"conid": S("Contract id from ibkr_conid"), "side": S("BUY or SELL"),
               "quantity": S("Whole shares"), "order_type": S("MKT, LMT, STP or STP_LMT"),
               "price": S("Limit price for LMT, stop trigger for STP and STP_LMT"),
               "limit_price": S("Limit price, STP_LMT only"), **BOT, **REASON},
     "required": ["conid", "side", "quantity", "order_type", "reason"]},
    {"name": "ibkr_bracket_order", "cmd": "bracket", "method": "POST", "write": True,
     "description": "Place a PAPER stock bracket: an entry (LMT at entry_price, or MKT if omitted) with an "
                    "attached stop-loss and profit target that cancel each other. For BUY, stop < entry "
                    "< target; for SELL (short), target < entry < stop.",
     "props": {"conid": S("Contract id"), "side": S("BUY or SELL"), "quantity": S("Whole shares"),
               "entry_price": S("Limit entry price; omit for a market entry"),
               "stop_price": S("Stop-loss trigger"), "target_price": S("Profit-target limit"), **BOT, **REASON},
     "required": ["conid", "side", "quantity", "stop_price", "target_price", "reason"]},
    {"name": "ibkr_option_order", "cmd": "option", "method": "POST", "write": True,
     "description": "Place one PAPER option order, LIMIT only, DAY, regular hours. BUY opens or adds to a "
                    "long call or put; it is capped by premium (price x quantity x 100) and contracts. "
                    "SELL only closes a long you hold: the broker refuses any sell that could leave a short "
                    "option that is not the short leg of a debit spread. Find option conids with ibkr_get "
                    "(/iserver/secdef/search, then /iserver/secdef/strikes, then /iserver/secdef/info).",
     "props": {"conid": S("Option contract id"), "side": S("BUY or SELL"), "quantity": S("Contracts"),
               "price": S("Limit price per share of the option, e.g. 2.35 (one contract costs 100x)"),
               **BOT, **REASON},
     "required": ["conid", "side", "quantity", "price", "reason"]},
    {"name": "ibkr_spread_order", "cmd": "spread", "method": "POST", "write": True,
     "description": "Place a PAPER debit vertical spread as one combo order, LIMIT only. Both legs must be "
                    "options on the same underlying, expiry and right. Calls: long_conid is the LOWER "
                    "strike. Puts: long_conid is the HIGHER strike. BUY opens (price = net debit per spread, "
                    "capped). SELL closes a spread you hold (price = net credit per spread). The price must "
                    "be below the strike width.",
     "props": {"long_conid": S("Option you buy when opening"), "short_conid": S("Option you sell when opening"),
               "side": S("BUY to open, SELL to close"), "quantity": S("Number of spreads"),
               "price": S("Net price per spread per share, e.g. 1.20"), **BOT, **REASON},
     "required": ["long_conid", "short_conid", "side", "quantity", "price", "reason"]},
    {"name": "ibkr_preview_order", "cmd": "preview", "method": "POST", "write": False,
     "description": "What-if preview: commission, margin and equity impact. Places nothing. Give conid for a "
                    "stock (MKT or LMT) or a single option (LMT, price required), or long_conid and "
                    "short_conid with price for a debit spread.",
     "props": {"conid": S("Stock or option contract id"), "long_conid": S("Spread: long leg"),
               "short_conid": S("Spread: short leg"), "side": S("BUY or SELL"),
               "quantity": S("Shares, contracts or spreads"), "order_type": S("Stocks: MKT or LMT"),
               "price": S("Limit price (net price for a spread)")},
     "required": ["side", "quantity"]},
    {"name": "ibkr_cancel_order", "cmd": "cancel", "method": "POST", "write": True,
     "description": "Cancel one open paper order by its IBKR order id (from ibkr_orders).",
     "props": {"order_id": S("IBKR order id")}, "required": ["order_id"]},
    {"name": "ibkr_orders", "cmd": "orders", "method": "GET", "write": False,
     "description": "Today's orders and their status.", "props": {}, "required": []},
    {"name": "ibkr_order_status", "cmd": "order_status", "method": "GET", "write": False,
     "description": "Full IBKR status of one order, including why it is Inactive or rejected.",
     "props": {"order_id": S("IBKR order id")}, "required": ["order_id"]},
    {"name": "ibkr_trades", "cmd": "trades", "method": "GET", "write": False,
     "description": "Recent executions (fills).", "props": {}, "required": []},
    {"name": "ibkr_limits", "cmd": "limits", "method": "GET", "write": False,
     "description": "The broker's order limits, whether trading is halted, and orders submitted today.",
     "props": {}, "required": []},
]
BY_NAME = {t["name"]: t for t in TOOLS}


def _broker(tool, args):
    url = f"{BROKER}/{tool['cmd']}"
    data = None
    if tool["method"] == "POST":
        data = json.dumps({k: str(v) for k, v in args.items() if v not in (None, "")}).encode()
    req = urllib.request.Request(url, data=data, method=tool["method"],
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return False, resp.read().decode()
    except urllib.error.HTTPError as e:
        return True, e.read().decode(errors="replace")[:1500]
    except (urllib.error.URLError, OSError) as e:
        return True, json.dumps({"error": "IBKR trade service is not running", "detail": str(e)})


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
                        "capabilities": {"tools": {}}, "serverInfo": {"name": "ibkr-trade", "version": "1.0"}})
    elif method == "ping":
        _reply(msg_id, {})
    elif method == "tools/list":
        _reply(msg_id, {"tools": [{
            "name": t["name"], "description": t["description"],
            "inputSchema": {"type": "object", "properties": t["props"], "required": t["required"],
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": not t["write"], "destructiveHint": t["write"]},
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
