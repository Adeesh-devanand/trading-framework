#!/usr/bin/env python3
"""preToolUse gate for the web-researcher agent: allow ONLY web_search and web_fetch.

kiro-cli pipes the hook event as JSON on stdin. Exit 0 allows the tool; exit 2 blocks it and
stderr is shown to the model. Anything unexpected also blocks, so the gate fails closed.
"""

import json
import re
import sys
import time

ALLOWED = re.compile(r"(?:^|[/:@])(?:web_search|web_fetch)$")
LOG = "/home/ec2-user/workplace/trading-desk/state/web-gate.log"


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
        print("web-researcher gate: unreadable hook event, blocking.", file=sys.stderr)
        return 2
    name = str(event.get("tool_name") or event.get("toolName") or event.get("name") or "")
    if name and ALLOWED.search(name):
        _log("ALLOW", name)
        return 0
    _log("DENY", name or "<none>")
    print(f"Blocked: {name or 'this tool'} is not available to the web-researcher agent. "
          "Only web_search and web_fetch are allowed.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
