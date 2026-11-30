#!/bin/bash
# Phase 1: install the IB Gateway service on the trading host. Run as root from the repo checkout:
#   sudo bash /opt/trading-framework/deploy/ib-gateway/install.sh
# Copies the compose file, secret loader and unit into root-owned locations, because the unit runs as
# root and must not execute files the trader user can edit. Enables the unit but does NOT start it:
# starting logs in to the paper account, which logs out the Client Portal gateway on the KiroCrew box.
# Start it in Phase 2, after cutover.sh.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"

install -d -m 0755 -o root -g root /opt/ib-gateway
install -m 0644 -o root -g root "$SRC/docker-compose.yml" /opt/ib-gateway/docker-compose.yml
install -m 0700 -o root -g root "$SRC/load-secrets.sh" /opt/ib-gateway/load-secrets.sh
install -m 0644 -o root -g root "$SRC/ib-gateway.service" /etc/systemd/system/ib-gateway.service
chown root:root /etc/trading
chmod 0700 /etc/trading

docker pull "$(awk '/image:/ {print $2}' /opt/ib-gateway/docker-compose.yml)"
systemctl daemon-reload
systemctl enable ib-gateway.service
echo "ib-gateway installed and enabled, not started. Next: Phase 2 in deploy/README.md."
