#!/usr/bin/env python3
"""preToolUse gate for the ibkr-paper-trader agent: allow ONLY the ibkr-ro read tools
and the ibkr-trade paper-order tools. Fails closed, same as analyst_gate.py."""

import json
import re
import sys
import time

ALLOWED = re.compile(
    r"(?:^|[/:@])(?:ibkr-(?:ro|trade)[/:_]+)?"
    r"ibkr_(?:status|init|accounts|positions|summary|conid|snapshot|history|get|"
    r"place_order|bracket_order|option_order|spread_order|preview_order|cancel_order|"
    r"orders|order_status|trades|limits)$"
)
LOG = "/home/ec2-user/workplace/ibkr-gateway/trader-gate.log"


def _log(decision, name):
    try:
        with open(LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {decision} {name}\n")
    except OSError:
        pass


def main():
    try:
        event = json.load(sys.stdin)
    except Exception:
        print("ibkr-paper-trader gate: unreadable hook event, blocking.", file=sys.stderr)
        return 2
    name = str(event.get("tool_name") or event.get("toolName") or event.get("name") or "")
    if name and ALLOWED.search(name):
        _log("ALLOW", name)
        return 0
    _log("DENY", name or "<none>")
    print(f"Blocked: {name or 'this tool'} is not available to the ibkr-paper-trader agent.",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
