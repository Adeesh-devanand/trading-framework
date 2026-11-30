#!/usr/bin/env python3
"""Paper-only trading broker for the IBKR Client Portal Gateway.

Runs as the dedicated user `ibkrtrade` on 127.0.0.1:5002. guard.sh lets only this
user, ibkrro and root reach the gateway on port 5000. It answers a fixed set of
commands; there is no pass-through here.

Safety checks on every order (they live here, not in the agent, so a prompt
cannot talk its way past them):
  * every account the gateway reports must be a paper account (id starts with
    DU, type DEMO); if a live account ever appears, all orders are refused
  * the halt file /etc/ibkr-trade/HALT stops new orders (cancels still work)
  * DAY orders only, no trading outside regular hours
  * stocks: USD stocks, MKT/LMT/STP/STP_LMT, per-order notional and share caps
  * options: USD options, LIMIT orders only, long options and debit vertical
    spreads only. After any order, every short option the account could end up
    holding (current positions plus working sells) must be covered by a long
    option on the same underlying, expiry and right at a strike that makes the
    pair a debit spread. So no order can leave a naked short option.
    Opening orders are capped by premium paid and contract count.
  * per-bot caps: an order may name a bot (e.g. intraday, swing). Its order id is
    prefixed with the bot name, and the bot's caps in limits.json apply on top of
    the account-wide ones (orders per day, open orders, notional, premium...)
  * limits come from /etc/ibkr-trade/limits.json (root-owned, read on every order)
  * every request and every IBKR reply is appended to the audit log
"""

import datetime
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The environment overrides exist only so the broker can be tested against a stub.
_UPSTREAM = os.environ.get("IBKR_TRADE_UPSTREAM", "https://127.0.0.1:5000/v1/api")
_PORT = int(os.environ.get("IBKR_TRADE_PORT", "5002"))
LISTEN = ("127.0.0.1", _PORT)
ALLOWED_HOSTS = {f"127.0.0.1:{_PORT}", f"localhost:{_PORT}"}
_ETC = os.environ.get("IBKR_TRADE_ETC", "/etc/ibkr-trade")
LIMITS_FILE = os.path.join(_ETC, "limits.json")
HALT_FILE = os.path.join(_ETC, "HALT")
AUDIT = os.environ.get("IBKR_TRADE_AUDIT", "/var/log/ibkr-trade/orders.jsonl")

_CTX = ssl.create_default_context()
_CTX.check_hostname = False   # self-signed cert on loopback only
_CTX.verify_mode = ssl.CERT_NONE

CONID = re.compile(r"\d{1,12}")
ORDER_ID = re.compile(r"-?\d{1,20}")
QTY = re.compile(r"\d{1,7}")
PRICE = re.compile(r"\d{1,6}(\.\d{1,4})?")
BOT = re.compile(r"[a-z][a-z0-9_]{0,23}")
SIDES = {"BUY", "SELL"}
TYPES = {"MKT", "LMT", "STP", "STP_LMT"}
SPREAD_CONID_USD = "28812380"   # IBKR's spread conid for USD combos
LIVE_STATUSES = {"Submitted", "PreSubmitted", "PendingSubmit", "Inactive"}
_LOCK = threading.Lock()   # one order at a time, so the caps cannot be raced


def _audit(event, **data):
    row = {"ts": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z", "event": event, **data}
    with open(AUDIT, "a") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _upstream(method, path, body=None, timeout=20):
    data, headers = None, {"User-Agent": "ibkr-trade-broker/2.0"}
    if method in ("POST", "DELETE") and body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(_UPSTREAM + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, context=_CTX, timeout=timeout) as resp:
        raw = resp.read().decode() or "null"
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:2000]}


class Refused(Exception):
    pass


def _limits():
    with open(LIMITS_FILE) as f:
        return json.load(f)


def _paper_account():
    accts = _upstream("GET", "/portfolio/accounts") or []
    if not accts:
        raise Refused("gateway returned no accounts (not logged in?)")
    bad = [a.get("accountId") for a in accts
           if not str(a.get("accountId", "")).startswith("DU") or a.get("type") != "DEMO"]
    if bad:
        _audit("live_account_detected", accounts=bad)
        raise Refused(f"non-paper account(s) visible to the gateway: {bad}; all orders refused")
    _upstream("GET", "/iserver/accounts")   # IBKR requires this call before order endpoints
    return accts[0]["accountId"]


def _arg(q, key, pattern, required=True):
    v = q.get(key)
    if v is None or v == "":
        if required:
            raise ValueError(f"missing '{key}'")
        return None
    v = str(v)
    if not pattern.fullmatch(v):
        raise ValueError(f"invalid '{key}'")
    return v


# ---------------------------------------------------------------- bots and caps

def _bot(q, lim):
    """Returns (bot name or None, that bot's caps)."""
    bots = lim.get("bots") or {}
    name = q.get("bot")
    if name in (None, ""):
        if lim.get("require_bot"):
            raise Refused(f"every order must name a bot; known bots: {sorted(bots)}")
        return None, {}
    name = str(name)
    if not BOT.fullmatch(name):
        raise ValueError("invalid 'bot' (lowercase letters, digits, underscore)")
    if bots and name not in bots:
        raise Refused(f"unknown bot '{name}'; known bots: {sorted(bots)}")
    return name, bots.get(name, {})


def _cap(key, *sources):
    """The tightest value of `key` across the account-wide and bot limit dicts."""
    vals = [s[key] for s in sources if isinstance(s, dict) and s.get(key) is not None]
    return min(vals) if vals else None


def _coid(bot):
    return f"{bot or 'kc'}-{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------- contracts

_INFO = {}


def _contract_info(conid):
    conid = str(conid)
    if conid not in _INFO:
        info = _upstream("GET", f"/iserver/contract/{conid}/info")
        if not isinstance(info, dict):
            raise Refused(f"no contract info for {conid}")
        _INFO[conid] = info
    return _INFO[conid]


def _sectype(info):
    return info.get("instrument_type") or info.get("secType")


def _contract(conid):
    info = _contract_info(conid)
    if _sectype(info) != "STK":
        raise Refused("only stocks are allowed here; use the option or spread order for options")
    if info.get("currency") != "USD":
        raise Refused("only USD-listed stocks are allowed")
    return info


def _option(conid):
    info = _contract_info(conid)
    if _sectype(info) != "OPT":
        raise Refused(f"contract {conid} is not an option")
    if info.get("currency") != "USD":
        raise Refused("only USD options are allowed")
    try:
        return {"conid": int(conid), "und": int(info["underlying_con_id"]),
                "expiry": str(info.get("maturity_date") or info.get("expiry_full")),
                "right": str(info["right"])[:1].upper(), "strike": float(info["strike"]),
                "mult": float(info.get("multiplier") or 100), "symbol": info.get("symbol"),
                "local_symbol": info.get("local_symbol")}
    except (KeyError, TypeError, ValueError):
        raise Refused(f"contract info for option {conid} is incomplete")


def _last_price(conid):
    path = "/iserver/marketdata/snapshot?" + urllib.parse.urlencode({"conids": conid, "fields": "31,84,86"})
    for _ in range(4):
        rows = _upstream("GET", path) or []
        if rows and any(k in rows[0] for k in ("31", "84", "86")):
            r = rows[0]
            for k in ("31", "86", "84"):
                if k in r:
                    try:
                        return float(str(r[k]).lstrip("CH"))
                    except ValueError:
                        pass
        time.sleep(1.5)
    raise Refused("no quote available to size-check this order")


# ---------------------------------------------------------------- orders, positions, counts

def _open_orders():
    data = _upstream("GET", "/iserver/account/orders") or {}
    return [o for o in data.get("orders", []) if o.get("status") in LIVE_STATUSES]


def _positions(acct):
    rows = _upstream("GET", f"/portfolio2/{acct}/positions")
    if not isinstance(rows, list):
        rows = _upstream("GET", f"/portfolio/{acct}/positions/0") or []
    out = {}
    for r in rows:
        try:
            cid = int(r.get("conid"))
        except (TypeError, ValueError):
            continue
        out[cid] = out.get(cid, 0.0) + float(r.get("position") or 0)
    return out


def _legs(conidex):
    """'28812380;;;A/1,B/-1' -> [(A, 1), (B, -1)]; a plain conid -> []."""
    if ";;;" not in str(conidex):
        return []
    legs = []
    for part in str(conidex).split(";;;", 1)[1].split(","):
        cid, _, ratio = part.partition("/")
        legs.append((int(cid), int(ratio or 1)))
    return legs


def _order_effects(o):
    """Position change per conid if this order fills: [(conid, delta)]."""
    qty = float(o.get("remainingQuantity", o.get("quantity", 0)) or 0)
    sign = 1 if str(o.get("side", "")).upper().startswith("B") else -1
    legs = _legs(o.get("conidex", ""))
    if legs:
        return [(cid, sign * ratio * qty) for cid, ratio in legs], True
    return [(int(o.get("conid")), sign * qty)], False


def _worst_book(acct, new_orders):
    """Positions as they could end up: current positions, plus every working sell and
    every working spread (spreads fill all legs together), plus the new orders.
    Working single-leg buys are left out because they may never fill."""
    book = dict(_positions(acct))
    for o in _open_orders() + [dict(n, remainingQuantity=n["quantity"]) for n in new_orders]:
        try:
            effects, atomic = _order_effects(o)
        except (TypeError, ValueError):
            continue
        for cid, delta in effects:
            if cid == int(SPREAD_CONID_USD):
                continue   # a combo IBKR lists without its legs; it is not a real contract
            if atomic or delta < 0:
                book[cid] = book.get(cid, 0.0) + delta
    return book


def _uncovered_shorts(book):
    """Short options in `book` not covered as the short leg of a debit vertical."""
    groups = {}
    for cid, qty in book.items():
        if abs(qty) < 1e-9:
            continue
        info = _contract_info(cid)
        if _sectype(info) != "OPT":
            continue
        o = _option(cid)
        groups.setdefault((o["und"], o["expiry"], o["right"]), []).append((o["strike"], qty, o["local_symbol"]))
    problems = []
    for (_, _, right), rows in groups.items():
        longs = [[s, q] for s, q, _ in rows if q > 0]
        shorts = [(s, -q, name) for s, q, name in rows if q < 0]
        # Calls: a short at K is covered by a long at a strike <= K. Puts: >= K.
        calls = right == "C"
        shorts.sort(key=lambda r: r[0], reverse=not calls)
        longs.sort(key=lambda r: r[0], reverse=not calls)
        pool, i = 0.0, 0
        for strike, need, name in shorts:
            while i < len(longs) and (longs[i][0] <= strike if calls else longs[i][0] >= strike):
                pool += longs[i][1]
                i += 1
            take = min(pool, need)
            pool -= take
            if need - take > 1e-9:
                problems.append(f"{need - take:g} x {name or strike}")
    return problems


def _today_count(bot=None):
    today = datetime.datetime.utcnow().date().isoformat()
    n = 0
    try:
        with open(AUDIT) as f:
            for line in f:
                if not line.startswith('{"ts": "' + today) or '"event": "submitted"' not in line:
                    continue
                if bot is not None:
                    try:
                        if json.loads(line).get("bot") != bot:
                            continue
                    except ValueError:
                        continue
                n += 1
    except FileNotFoundError:
        pass
    return n


def _check_counts(lim, bot, bot_lim):
    if os.path.exists(HALT_FILE):
        raise Refused("trading is halted (halt file present)")
    if _today_count() >= lim["max_orders_per_day"]:
        raise Refused(f"daily cap of {lim['max_orders_per_day']} submitted orders reached")
    open_orders = _open_orders()
    if len(open_orders) + 1 > lim["max_open_orders"]:
        raise Refused(f"open-order cap of {lim['max_open_orders']} reached")
    if bot:
        cap = bot_lim.get("max_orders_per_day")
        if cap is not None and _today_count(bot) >= cap:
            raise Refused(f"bot '{bot}' reached its daily cap of {cap} orders")
        cap = bot_lim.get("max_open_orders")
        mine = [o for o in open_orders if str(o.get("order_ref", "")).startswith(bot + "-")]
        if cap is not None and len(mine) + 1 > cap:
            raise Refused(f"bot '{bot}' reached its open-order cap of {cap}")


def _check(orders, lim, bot=None, bot_lim=None):
    """Stock order checks (place and bracket)."""
    bot_lim = bot_lim or {}
    _check_counts(lim, bot, bot_lim)
    parent = orders[0]
    max_shares = _cap("max_shares_per_order", lim, bot_lim)
    if parent["quantity"] > max_shares:
        raise Refused(f"quantity above {max_shares} shares")
    ref = parent.get("price") or _last_price(str(parent["conid"]))
    notional = ref * parent["quantity"]
    max_notional = _cap("max_order_notional_usd", lim, bot_lim)
    if notional > max_notional:
        raise Refused(f"order notional ${notional:,.0f} above cap ${max_notional:,}")
    return notional


def _check_option(acct, order, opening, premium, contracts, lim, bot, bot_lim):
    opt_lim = lim.get("options") or {}
    if opt_lim.get("enabled") is False:
        raise Refused("option trading is disabled in limits.json")
    _check_counts(lim, bot, bot_lim)
    if opening:
        cap = _cap("max_contracts_per_order", opt_lim, bot_lim)
        if cap is not None and contracts > cap:
            raise Refused(f"{contracts} contracts above cap {cap}")
        cap = _cap("max_premium_per_order_usd", opt_lim, bot_lim)
        if cap is not None and premium > cap:
            raise Refused(f"premium ${premium:,.2f} above cap ${cap:,}")
    problems = _uncovered_shorts(_worst_book(acct, [order]))
    if problems:
        raise Refused("this order could leave short options that are not the short leg of a debit "
                      f"spread: {', '.join(problems)}. Only long options and debit spreads are allowed.")


# ---------------------------------------------------------------- order building and submission

def _order(conid, side, qty, otype, price=None, aux=None, coid=None, parent=None):
    o = {"conid": int(conid), "side": side, "quantity": int(qty), "tif": "DAY",
         "outsideRTH": False, "orderType": otype.replace("_", " "),
         "cOID": coid or _coid(None)}
    if otype == "LMT":
        o["price"] = float(price)
    elif otype == "STP":
        o["price"] = float(price)          # IBKR: price holds the stop trigger for STP
    elif otype == "STP_LMT":
        o["price"], o["auxPrice"] = float(price), float(aux)
    if parent:
        o["parentId"] = parent
    return o


def _submit(acct, orders, lim):
    reply = _upstream("POST", f"/iserver/account/{acct}/orders", {"orders": orders})
    _audit("ibkr_reply", reply=reply)
    # IBKR asks one confirmation question per warning per leg (a bracket can raise 6+).
    # Answer allowed ones until IBKR stops asking; never report success while a question is open.
    for _ in range(25):
        if not (isinstance(reply, list) and reply and "id" in reply[0] and "message" in reply[0]):
            break
        ids = set(map(str, reply[0].get("messageIds") or []))
        if not ids <= set(map(str, lim.get("auto_confirm_message_ids", []))) and not lim.get("auto_confirm_all_warnings"):
            _audit("needs_confirmation", reply=reply)
            raise Refused(f"IBKR asked for confirmation not on the allow list: {reply[0].get('message')}")
        reply = _upstream("POST", f"/iserver/reply/{reply[0]['id']}", {"confirmed": True})
        _audit("ibkr_reply", reply=reply)
    placed = isinstance(reply, list) and reply and all("order_id" in r for r in reply)
    if not placed:
        _audit("not_placed", reply=reply)
        raise Refused(f"IBKR did not confirm the order as placed: {str(reply)[:300]}")
    return reply


def _side(q):
    s = str(q.get("side", "")).upper()
    if s not in SIDES:
        raise ValueError("side must be BUY or SELL")
    return s


def _go(acct, orders, lim, bot, q, **extra):
    _audit("submit", account=acct, bot=bot, orders=orders, reason=q.get("reason"), **extra)
    reply = _submit(acct, orders, lim)
    _audit("submitted", account=acct, bot=bot, orders=orders, reply=reply, **extra)
    return {"account": acct, "bot": bot, "orders": orders, "ibkr": reply, **extra}


# ---------------------------------------------------------------- stock commands

def c_place(q):
    lim = _limits()
    bot, bot_lim = _bot(q, lim)
    conid, side = _arg(q, "conid", CONID), _side(q)
    qty = int(_arg(q, "quantity", QTY))
    otype = str(q.get("order_type", "")).upper()
    if otype not in TYPES:
        raise ValueError(f"order_type must be one of {sorted(TYPES)}")
    price = _arg(q, "price", PRICE, required=otype != "MKT")
    aux = _arg(q, "limit_price", PRICE, required=otype == "STP_LMT")
    if otype == "STP_LMT":
        price, aux = aux, price   # IBKR: price = limit, auxPrice = stop
    with _LOCK:
        acct = _paper_account()
        _contract(conid)
        orders = [_order(conid, side, qty, otype, price, aux, coid=_coid(bot))]
        notional = _check(orders, lim, bot, bot_lim)
        return _go(acct, orders, lim, bot, q, notional=notional)


def c_bracket(q):
    lim = _limits()
    bot, bot_lim = _bot(q, lim)
    conid, side = _arg(q, "conid", CONID), _side(q)
    qty = int(_arg(q, "quantity", QTY))
    entry = _arg(q, "entry_price", PRICE, required=False)
    stop = float(_arg(q, "stop_price", PRICE))
    target = float(_arg(q, "target_price", PRICE))
    ref_long = side == "BUY"
    exit_side = "SELL" if ref_long else "BUY"
    with _LOCK:
        acct = _paper_account()
        _contract(conid)
        ref = float(entry) if entry else _last_price(conid)
        if ref_long and not (stop < ref < target) or (not ref_long) and not (target < ref < stop):
            raise Refused(f"stop/target on the wrong side of entry ~{ref} for a {side}")
        parent = _order(conid, side, qty, "LMT" if entry else "MKT", entry, coid=_coid(bot))
        orders = [parent,
                  _order(conid, exit_side, qty, "STP", stop, coid=_coid(bot), parent=parent["cOID"]),
                  _order(conid, exit_side, qty, "LMT", target, coid=_coid(bot), parent=parent["cOID"])]
        notional = _check(orders, lim, bot, bot_lim)
        return _go(acct, orders, lim, bot, q, notional=notional)


# ---------------------------------------------------------------- option commands

def c_option(q):
    """One option, LIMIT only. BUY opens or adds to a long (capped); SELL must close
    an existing long without leaving any short option uncovered."""
    lim = _limits()
    bot, bot_lim = _bot(q, lim)
    conid, side = _arg(q, "conid", CONID), _side(q)
    qty = int(_arg(q, "quantity", QTY))
    price = float(_arg(q, "price", PRICE))
    if qty < 1 or price <= 0:
        raise ValueError("quantity and price must be positive")
    with _LOCK:
        acct = _paper_account()
        opt = _option(conid)
        order = {"conid": int(conid), "side": side, "quantity": qty, "tif": "DAY", "outsideRTH": False,
                 "orderType": "LMT", "price": price, "cOID": _coid(bot)}
        premium = price * qty * opt["mult"]
        _check_option(acct, order, side == "BUY", premium, qty, lim, bot, bot_lim)
        return _go(acct, [order], lim, bot, q, premium=premium, contract=opt["local_symbol"])


def _vertical(long_conid, short_conid):
    lo, sh = _option(long_conid), _option(short_conid)
    for key in ("und", "expiry", "right", "mult"):
        if lo[key] != sh[key]:
            raise Refused(f"spread legs differ in {key}: {lo[key]} vs {sh[key]}; only vertical spreads are allowed")
    if lo["strike"] == sh["strike"]:
        raise Refused("spread legs have the same strike")
    debit = lo["strike"] < sh["strike"] if lo["right"] == "C" else lo["strike"] > sh["strike"]
    if not debit:
        raise Refused("that is a credit spread; only debit spreads are allowed (calls: buy the lower strike, "
                      "puts: buy the higher strike)")
    return lo, sh, abs(sh["strike"] - lo["strike"])


def c_spread(q):
    """Debit vertical, LIMIT only. BUY opens (price = net debit paid per spread, capped);
    SELL closes an existing one (price = net credit received per spread)."""
    lim = _limits()
    bot, bot_lim = _bot(q, lim)
    long_c, short_c = _arg(q, "long_conid", CONID), _arg(q, "short_conid", CONID)
    side = _side(q)
    qty = int(_arg(q, "quantity", QTY))
    price = float(_arg(q, "price", PRICE))
    if qty < 1 or price <= 0:
        raise ValueError("quantity and price must be positive")
    with _LOCK:
        acct = _paper_account()
        lo, sh, width = _vertical(long_c, short_c)
        if price >= width:
            raise Refused(f"net price {price} is not below the spread width {width:g}")
        order = {"conidex": f"{SPREAD_CONID_USD};;;{long_c}/1,{short_c}/-1", "side": side, "quantity": qty,
                 "tif": "DAY", "outsideRTH": False, "orderType": "LMT", "price": price, "cOID": _coid(bot)}
        premium = price * qty * lo["mult"]
        _check_option(acct, order, side == "BUY", premium, qty, lim, bot, bot_lim)
        return _go(acct, [order], lim, bot, q, premium=premium,
                   contract=f"{lo['local_symbol']} / {sh['local_symbol']}", width=width)


# ---------------------------------------------------------------- other commands

def c_preview(q):
    """What-if for a stock (MKT/LMT), a single option (LMT) or a debit spread (LMT). Places nothing."""
    side = _side(q)
    qty = int(_arg(q, "quantity", QTY))
    acct = _paper_account()
    if q.get("long_conid") or q.get("short_conid"):
        long_c, short_c = _arg(q, "long_conid", CONID), _arg(q, "short_conid", CONID)
        _vertical(long_c, short_c)
        order = {"conidex": f"{SPREAD_CONID_USD};;;{long_c}/1,{short_c}/-1", "side": side, "quantity": qty,
                 "tif": "DAY", "orderType": "LMT", "price": float(_arg(q, "price", PRICE))}
    else:
        conid = _arg(q, "conid", CONID)
        if _sectype(_contract_info(conid)) == "OPT":
            _option(conid)
            order = {"conid": int(conid), "side": side, "quantity": qty, "tif": "DAY", "orderType": "LMT",
                     "price": float(_arg(q, "price", PRICE))}
        else:
            otype = str(q.get("order_type", "MKT")).upper()
            if otype not in ("MKT", "LMT"):
                raise ValueError("preview supports MKT or LMT")
            price = _arg(q, "price", PRICE, required=otype == "LMT")
            _contract(conid)
            order = _order(conid, side, qty, otype, price)
    return _upstream("POST", f"/iserver/account/{acct}/orders/whatif", {"orders": [order]})


def c_cancel(q):
    oid = _arg(q, "order_id", ORDER_ID)
    acct = _paper_account()
    try:
        reply = _upstream("DELETE", f"/iserver/account/{acct}/order/{oid}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        _audit("cancel", account=acct, order_id=oid, code=e.code, detail=detail)
        if "inactive" in detail.lower():
            return {"order_id": oid, "cancelled": False, "inactive": True,
                    "detail": "IBKR holds this order as Inactive: it is not working at the exchange and "
                              "cannot fill or be cancelled through the API. See ibkr_order_status for why."}
        raise urllib.error.HTTPError(e.url, e.code, detail, e.headers, None)
    _audit("cancel", account=acct, order_id=oid, reply=reply)
    return reply


def c_status(q):
    oid = _arg(q, "order_id", ORDER_ID)
    _paper_account()
    return _upstream("GET", f"/iserver/account/order/status/{oid}")


def c_orders(q):
    _paper_account()
    return _upstream("GET", "/iserver/account/orders")


def c_trades(q):
    _paper_account()
    return _upstream("GET", "/iserver/account/trades")


def c_limits(q):
    lim = _limits()
    out = {"limits": lim, "halted": os.path.exists(HALT_FILE), "submitted_today": _today_count()}
    if lim.get("bots"):
        out["submitted_today_by_bot"] = {b: _today_count(b) for b in lim["bots"]}
    return out


GETS = {"orders": c_orders, "trades": c_trades, "limits": c_limits, "order_status": c_status}
POSTS = {"place": c_place, "bracket": c_bracket, "option": c_option, "spread": c_spread,
         "preview": c_preview, "cancel": c_cancel}


class Handler(BaseHTTPRequestHandler):
    server_version = "ibkr-trade-broker"

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _run(self, table, q):
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            return self._send(403, {"error": "bad host"})
        fn = table.get(urllib.parse.urlsplit(self.path).path.strip("/"))
        if fn is None:
            return self._send(404, {"error": "unknown command", "commands": sorted(GETS) + sorted(POSTS)})
        try:
            self._send(200, fn(q))
        except Refused as e:
            _audit("refused", command=self.path, args=q, reason=str(e))
            self._send(409, {"error": "refused", "detail": str(e)})
        except ValueError as e:
            self._send(400, {"error": "bad argument", "detail": str(e)})
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            _audit("ibkr_http_error", command=self.path, code=e.code, detail=detail)
            self._send(502, {"error": f"IBKR returned HTTP {e.code}", "detail": detail})
        except Exception as e:  # noqa: BLE001
            self._send(503, {"error": "IBKR unavailable", "detail": str(e)[:300]})

    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
        self._run(GETS, q)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 10000:
            return self._send(413, {"error": "body too large"})
        try:
            q = json.loads(self.rfile.read(n) or b"{}")
            assert isinstance(q, dict)
        except Exception:  # noqa: BLE001
            return self._send(400, {"error": "body must be a JSON object"})
        self._run(POSTS, q)

    def _refuse(self):
        self._send(405, {"error": "only GET and POST"})

    do_PUT = do_DELETE = do_PATCH = _refuse

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()
