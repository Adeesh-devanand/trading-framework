#!/usr/bin/env python3
"""Read-only IBKR data client.

Usage:
  ibkr_read.py status                       session status
  ibkr_read.py init                         start a market-data session if quotes are empty
  ibkr_read.py accounts                     list accounts
  ibkr_read.py positions [ACCOUNT]          open positions
  ibkr_read.py summary [ACCOUNT]            NAV, cash, margin
  ibkr_read.py conid SYMBOL                 look up contract ids for a stock
  ibkr_read.py snapshot CONID[,CONID...]    quote snapshot
  ibkr_read.py history CONID [PERIOD] [BAR] OHLCV bars, default 1y and 1d

Prints JSON. Exit code 0 on success, 1 on error.
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BROKER = "http://127.0.0.1:5001"


def fetch(cmd, params=None):
    url = f"{BROKER}/{cmd}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=90) as resp:
            return 0, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        try:
            return 1, json.loads(e.read().decode())
        except ValueError:
            return 1, {"error": f"HTTP {e.code}"}
    except (urllib.error.URLError, OSError) as e:
        return 1, {"error": "IBKR data service is not running", "detail": str(e)}


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, a = argv[0], argv[1:]
    if cmd in ("status", "init", "accounts"):
        params = {}
    elif cmd in ("positions", "summary"):
        params = {"account": a[0]} if a else {}
    elif cmd == "conid" and a:
        params = {"symbol": a[0]}
    elif cmd == "snapshot" and a:
        params = {"conids": a[0]}
    elif cmd == "history" and a:
        params = {"conid": a[0], "period": a[1] if len(a) > 1 else "1y",
                  "bar": a[2] if len(a) > 2 else "1d"}
    else:
        print(__doc__, file=sys.stderr)
        return 1
    code, out = fetch(cmd, params)
    json.dump(out, sys.stdout, indent=1)
    print()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
