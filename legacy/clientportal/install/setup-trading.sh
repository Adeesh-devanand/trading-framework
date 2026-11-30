#!/bin/bash
# Install PAPER trading for IBKR. Run as root from an SSM shell:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/setup-trading.sh
# Adds a separate paper-only trade broker (user ibkrtrade, 127.0.0.1:5002) next to the
# read-only broker, which is left unchanged. The ibkr-analyst agent stays read-only.
#
# Halt all new orders:   sudo touch /etc/ibkr-trade/HALT
# Resume:                sudo rm /etc/ibkr-trade/HALT
# Change limits:         sudo nano /etc/ibkr-trade/limits.json   (read on every order)
# Audit log:             sudo tail /var/log/ibkr-trade/orders.jsonl
set -euo pipefail
SRC=/home/ec2-user/workplace/ibkr-gateway

id ibkrtrade >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin ibkrtrade

mkdir -p /opt/ibkr-trade /etc/ibkr-trade /var/log/ibkr-trade
# Keep the previous copies as *.prev so a reinstall can be rolled back. A file that already
# matches its source is skipped, so running this twice keeps the real previous version.
for pair in "install/trade_broker.py:/opt/ibkr-trade/trade_broker.py" "ibkr_trade_mcp.py:/opt/ibkr-trade/ibkr_trade_mcp.py" \
            "install/trader_gate.py:/opt/ibkr-trade/trader_gate.py"; do
  src="$SRC/${pair%%:*}"; dst="${pair#*:}"
  if [ -f "$dst" ] && ! cmp -s "$src" "$dst"; then cp -p "$dst" "$dst.prev"; fi
done
python3 -m py_compile "$SRC/install/trade_broker.py" "$SRC/ibkr_trade_mcp.py" "$SRC/install/trader_gate.py"
install -m 0755 -o root -g root "$SRC/install/trade_broker.py" /opt/ibkr-trade/trade_broker.py
install -m 0755 -o root -g root "$SRC/ibkr_trade_mcp.py" /opt/ibkr-trade/ibkr_trade_mcp.py
install -m 0755 -o root -g root "$SRC/install/trader_gate.py" /opt/ibkr-trade/trader_gate.py
if [ ! -s /etc/ibkr-trade/limits.json ]; then
  install -m 0644 -o root -g root "$SRC/install/limits.json" /etc/ibkr-trade/limits.json
fi
chown root:root /etc/ibkr-trade && chmod 0755 /etc/ibkr-trade
chown ibkrtrade:ibkrtrade /var/log/ibkr-trade && chmod 0750 /var/log/ibkr-trade

install -m 0755 -o root -g root "$SRC/install/guard.sh" /opt/ibkr-gateway/guard.sh
/opt/ibkr-gateway/guard.sh

install -m 0644 -o root -g root "$SRC/install/ibkr-trade-broker.service" /etc/systemd/system/ibkr-trade-broker.service
systemctl daemon-reload
systemctl enable --now ibkr-trade-broker.service
systemctl restart ibkr-trade-broker.service   # pick up a reinstalled trade_broker.py

# Kiro Crew blocks agents from writing agent specs, so this step has to be done here.
install -m 0644 -o ec2-user -g ec2-user "$SRC/install/ibkr-paper-trader.json" /home/ec2-user/.kiro/agents/ibkr-paper-trader.json

sleep 3
echo "== Firewall chain"; iptables -S IBKR_GUARD
echo "== Service"; systemctl --no-pager --lines=3 status ibkr-trade-broker.service || true
echo "== Limits check"; curl -s http://127.0.0.1:5002/limits; echo
echo "== Orders check (paper account must be logged in)"; curl -s http://127.0.0.1:5002/orders | head -c 300; echo
