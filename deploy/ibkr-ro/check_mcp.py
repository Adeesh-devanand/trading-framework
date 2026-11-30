"""Talk to ibkr-ro over the analyst's SSH entry point and call each tool once."""
import json
import subprocess
import sys

CMD = ["/usr/bin/ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "UserKnownHostsFile=/home/ec2-user/.ssh/known_hosts",
       "-i", "/home/ec2-user/.ssh/ibkr_analyst_ed25519", "ibkr-ro@172.31.47.159"]
p = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
n = 0


def rpc(method, params=None):
    global n
    n += 1
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params or {}}) + "\n")
    p.stdin.flush()
    return json.loads(p.stdout.readline())


def tool(name, **args):
    r = rpc("tools/call", {"name": name, "arguments": args})["result"]
    return r["isError"], r["content"][0]["text"]


print(rpc("initialize")["result"]["serverInfo"])
print("tools:", [t["name"] for t in rpc("tools/list")["result"]["tools"]])
for name, args in [("ibkr_status", {}), ("ibkr_accounts", {}), ("ibkr_summary", {}), ("ibkr_positions", {}),
                   ("ibkr_conid", {"symbol": "AAPL"})]:
    err, text = tool(name, **args)
    print(f"{name} err={err}: {text[:300]}")
err, text = tool("ibkr_snapshot", conids="265598,756733")
print(f"ibkr_snapshot err={err}: {text[:400]}")
err, text = tool("ibkr_history", conid="265598", duration="1 M", bar="1 day")
h = json.loads(text) if not err else text
print("ibkr_history", err, h if err else {k: h[k] for k in ("symbol", "count", "truncated")}, h["bars"][-1] if not err else "")
p.stdin.close()
p.wait(timeout=10)
print("ssh exit", p.returncode, p.stderr.read()[:300])
sys.exit(0)
