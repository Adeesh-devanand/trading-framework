#!/bin/bash
# Phase 1 on trading-box: install the IB Gateway service. Run as root from a copy of this folder:
#   sudo bash deploy/ib-gateway/install.sh
# Copies the compose file, secret loader and unit into root-owned locations (the unit runs as root and
# must not execute files the ubuntu user can edit), pulls the pinned image, and reloads systemd.
# It does NOT enable or start the unit: starting logs in to the paper account, which logs out the
# Client Portal gateway on the KiroCrew box. Enable and start happen in Phase 2, after cutover.sh.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"

install -d -m 0755 -o root -g root /opt/ib-gateway
install -m 0644 -o root -g root "$SRC/docker-compose.yml" /opt/ib-gateway/docker-compose.yml
install -m 0700 -o root -g root "$SRC/load-secrets.sh" /opt/ib-gateway/load-secrets.sh
install -m 0644 -o root -g root "$SRC/ib-gateway.service" /etc/systemd/system/ib-gateway.service
install -d -m 0700 -o root -g root /etc/trading

docker pull "$(awk '/image:/ {print $2}' /opt/ib-gateway/docker-compose.yml)"
systemctl daemon-reload
echo "ib-gateway installed, NOT enabled or started. Next: Phase 2 in deploy/README.md."
