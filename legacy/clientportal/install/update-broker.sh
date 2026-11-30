#!/bin/bash
# Deploy the updated IBKR data broker and MCP server. Run as root from an SSM shell:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/update-broker.sh
# Keeps the previous copies as *.prev so you can roll back:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/update-broker.sh --rollback
set -euo pipefail
SRC=/home/ec2-user/workplace/ibkr-gateway
FILES=(/opt/ibkr-ro/broker.py /opt/ibkr-ro/ibkr_ro_mcp.py /opt/ibkr-ro/analyst_gate.py)

if [ "${1:-}" = "--rollback" ]; then
  for f in "${FILES[@]}"; do
    [ -f "$f.prev" ] && install -m 0755 -o root -g root "$f.prev" "$f"
  done
else
  # A file that already matches its source is skipped, so running this twice keeps the real previous version.
  for pair in "install/broker.py:/opt/ibkr-ro/broker.py" "ibkr_ro_mcp.py:/opt/ibkr-ro/ibkr_ro_mcp.py" \
              "install/analyst_gate.py:/opt/ibkr-ro/analyst_gate.py"; do
    src="$SRC/${pair%%:*}"; dst="${pair#*:}"
    if [ -f "$dst" ] && ! cmp -s "$src" "$dst"; then cp -p "$dst" "$dst.prev"; fi
  done
  python3 -m py_compile "$SRC/install/broker.py" "$SRC/ibkr_ro_mcp.py" "$SRC/install/analyst_gate.py"
  install -m 0755 -o root -g root "$SRC/install/broker.py" /opt/ibkr-ro/broker.py
  install -m 0755 -o root -g root "$SRC/ibkr_ro_mcp.py" /opt/ibkr-ro/ibkr_ro_mcp.py
  install -m 0755 -o root -g root "$SRC/install/analyst_gate.py" /opt/ibkr-ro/analyst_gate.py
fi

systemctl restart ibkr-ro-broker.service
sleep 3
systemctl --no-pager --lines=3 status ibkr-ro-broker.service || true
echo "== status via broker"
curl -s http://127.0.0.1:5001/status; echo
