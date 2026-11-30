#!/usr/bin/env bash
# Remove the read-only IBKR data broker from trading-box. Run as root.
set -euo pipefail
systemctl disable --now ibkr-data.service 2>/dev/null || true
rm -f /etc/systemd/system/ibkr-data.service
systemctl daemon-reload
rm -r /opt/ibkr-data 2>/dev/null || true
userdel ibkr-data 2>/dev/null || true
echo "ibkr-data removed"
