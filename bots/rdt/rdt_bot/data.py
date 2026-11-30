"""Read-only market data from the local IBKR broker (127.0.0.1:5001). No order access."""

import json
import time
import urllib.parse
import urllib.request
from typing import Dict, List

from .indicators import Bar

BROKER = "http://127.0.0.1:5001"
_CONIDS: Dict[str, int] = {}


def _get(cmd: str, **params) -> object:
    url = f"{BROKER}/{cmd}?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=90) as r:
        return json.loads(r.read().decode())


def conid(symbol: str) -> int:
    symbol = symbol.upper()
    if symbol not in _CONIDS:
        rows = _get("conid", symbol=symbol).get(symbol) or []
        us = [c["conid"] for r in rows for c in r.get("contracts", []) if c.get("isUS")]
        if not us:
            raise LookupError(f"no US contract for {symbol}")
        _CONIDS[symbol] = us[0]
    return _CONIDS[symbol]


def history(symbol: str, period: str = "5d", bar: str = "5min", retries: int = 2) -> List[Bar]:
    """OHLCV bars, oldest first, regular hours only (the broker does not request outside-RTH)."""
    for attempt in range(retries + 1):
        d = _get("history", conid=conid(symbol), period=period, bar=bar)
        rows = d.get("data") if isinstance(d, dict) else None
        if rows:
            return [Bar(int(x["t"]), float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]),
                        float(x["v"])) for x in rows]
        time.sleep(2 * (attempt + 1))   # first call can come back empty while IBKR warms up
    raise RuntimeError(f"no history for {symbol} ({period}, {bar}): {str(d)[:200]}")
