#!/usr/bin/env bash
# Install and start the trading firewall on trading-box. Run as root after setup-users.sh:
#   sudo bash deploy/host/install-firewall.sh
# Copies the script to a root-owned path (the unit runs as root and must not execute a file ubuntu can
# edit), enables the unit, applies the rules now, and makes ib-gateway.service require it.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"

install -m 0755 -o root -g root "$SRC/firewall.sh" /usr/local/sbin/trading-firewall
install -m 0644 -o root -g root "$SRC/trading-firewall.service" /etc/systemd/system/trading-firewall.service
systemctl daemon-reload
systemctl enable trading-firewall.service
systemctl restart trading-firewall.service
systemctl --no-pager --lines=2 status trading-firewall.service || true
echo "Next: reinstall ib-gateway (deploy/ib-gateway/install.sh) so its unit requires the firewall and the"
echo "container moves to the pinned subnet, then restart it and run deploy/checks/check_firewall.sh."
