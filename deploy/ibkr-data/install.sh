#!/usr/bin/env bash
# Install the read-only IBKR data broker on trading-box (127.0.0.1:5001, local only). Run as root:
#   sudo bash deploy/ibkr-data/install.sh
# Remove: sudo bash deploy/ibkr-data/uninstall.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"

id ibkr-data >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin ibkr-data
install -d -m 0755 -o root -g root /opt/ibkr-data
[ -x /opt/ibkr-data/venv/bin/python ] || python3 -m venv /opt/ibkr-data/venv
/opt/ibkr-data/venv/bin/pip -q install 'ib_async==2.1.0'
install -m 0755 -o root -g root "$SRC/broker.py" /opt/ibkr-data/
install -m 0644 -o root -g root "$SRC/ibkr-data.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ibkr-data.service
sleep 3
systemctl --no-pager --lines=3 status ibkr-data.service || true
