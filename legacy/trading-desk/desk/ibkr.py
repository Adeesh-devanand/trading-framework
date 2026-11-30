"""Read-only IBKR data through the local broker (127.0.0.1:5001). No LLM involved."""

import json
import urllib.error
import urllib.parse
import urllib.request

from .util import et_date_from_ms, et_today

BROKER = "http://127.0.0.1:5001"


class IbkrError(RuntimeError):
    pass


def call(cmd, **params):
    url = f"{BROKER}/{cmd}"
    params = {k: v for k, v in params.items() if v is not None}
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=90) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        raise IbkrError(f"{cmd}: HTTP {e.code} {e.read().decode(errors='replace')[:200]}")
    except (urllib.error.URLError, OSError) as e:
        raise IbkrError(f"{cmd}: broker unreachable ({e})")


def authenticated():
    try:
        return bool(call("status").get("authenticated"))
    except IbkrError:
        return False


def us_conid(symbol):
    data = call("conid", symbol=symbol.upper())
    for entry in data.get(symbol.upper(), []):
        if entry.get("assetClass") != "STK":
            continue
        for c in entry.get("contracts", []):
            if c.get("isUS"):
                return int(c["conid"])
    raise IbkrError(f"no US stock contract for {symbol}")


def snapshot(conid):
    rows = call("snapshot", conids=str(conid)) or [{}]
    return rows[0]


def is_live(snap):
    """IBKR prefixes the last price with C when it is the previous close (market closed)."""
    last = str(snap.get("last", "") or "")
    return bool(last) and not last.startswith("C")


def history(conid, period="1y", bar="1d"):
    data = call("history", conid=str(conid), period=period, bar=bar)
    bars = sorted(data.get("data") or [], key=lambda b: b["t"])
    meta = {k: data.get(k) for k in ("volumeFactor", "priceFactor", "mdAvailability", "outsideRth")}
    return bars, meta


def complete_bars(bars, snap):
    """Drop today's bar while the session is still trading, so every bar is a final close."""
    if bars and et_date_from_ms(bars[-1]["t"]) == et_today() and is_live(snap):
        return bars[:-1], True
    return bars, False


def account():
    accounts = call("accounts") or []
    if not accounts:
        raise IbkrError("no accounts returned")
    acct = accounts[0]
    summary = call("summary", account=acct["accountId"])
    raw_positions = call("positions", account=acct["accountId"]) or []

    def amount(key):
        v = summary.get(key) or {}
        return v.get("amount")

    positions = []
    for p in raw_positions:
        if not p.get("position"):
            continue
        positions.append({
            "conid": p.get("conid"),
            "symbol": p.get("contractDesc") or p.get("ticker"),
            "quantity": p.get("position"),
            "avg_cost": p.get("avgCost"),
            "market_price": p.get("mktPrice"),
            "market_value": p.get("mktValue"),
            "currency": p.get("currency"),
        })
    return {
        "account_id": acct.get("accountId"),
        "account_type": acct.get("type"),
        "currency": acct.get("currency"),
        "net_liquidation": amount("netliquidation"),
        "total_cash": amount("totalcashvalue"),
        "buying_power": amount("buyingpower"),
        "positions": positions,
    }
