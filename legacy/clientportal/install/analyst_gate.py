#!/usr/bin/env python3
"""preToolUse gate for the ibkr-analyst agent: allow ONLY the ibkr-ro read tools.

kiro-cli pipes the hook event as JSON on stdin. Exit 0 allows the tool; exit 2
blocks it and stderr is shown to the model. Anything unexpected (bad JSON, no
tool name) also blocks, so the gate fails closed.

This is an allowlist, so tools Kiro Crew adds later are blocked automatically.
"""

import json
import re
import sys
import time

ALLOWED = re.compile(
    r"(?:^|[/:@])(?:ibkr-ro[/:_]+)?"
    r"ibkr_(?:status|init|accounts|positions|summary|conid|snapshot|history|get)$"
)
LOG = "/home/ec2-user/workplace/ibkr-gateway/analyst-gate.log"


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
        print("ibkr-analyst gate: unreadable hook event, blocking.", file=sys.stderr)
        return 2
    name = str(event.get("tool_name") or event.get("toolName") or event.get("name") or "")
    if name and ALLOWED.search(name):
        _log("ALLOW", name)
        return 0
    _log("DENY", name or "<none>")
    print(f"Blocked: {name or 'this tool'} is not available to the ibkr-analyst agent. "
          "Only the ibkr_* read tools are allowed.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
