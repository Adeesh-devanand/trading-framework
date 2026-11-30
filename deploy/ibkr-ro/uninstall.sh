#!/usr/bin/env bash
# Remove the read-only broker and the ibkr-analyst SSH entry point from trading-box. Run as root.
set -euo pipefail
systemctl disable --now ibkr-ro-broker.service 2>/dev/null || true
rm -f /etc/systemd/system/ibkr-ro-broker.service /etc/ssh/sshd_config.d/60-ibkr-ro.conf
rm -f /etc/ssh/ibkr-ro/authorized_keys
rmdir /etc/ssh/ibkr-ro 2>/dev/null || true
sshd -t && systemctl reload ssh
systemctl daemon-reload
echo "removed; /opt/ibkr-ro and the ibkr-ro user are left in place"
