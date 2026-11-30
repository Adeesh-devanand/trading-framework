#!/bin/bash
# One-time install. Run as root from an SSM shell:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/setup.sh
set -euo pipefail
SRC=/home/ec2-user/workplace/ibkr-gateway

id ibkrgw >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin ibkrgw
id ibkrro >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin ibkrro

mkdir -p /opt/ibkr-gateway /opt/ibkr-ro
if [ ! -d /opt/ibkr-gateway/clientportal.gw ]; then
  cp -a "$SRC/clientportal.gw" /opt/ibkr-gateway/
fi
chown -R ibkrgw:ibkrgw /opt/ibkr-gateway/clientportal.gw
chmod -R go-rwx /opt/ibkr-gateway/clientportal.gw

# Root-owned and not writable by ec2-user, so agents cannot change them.
install -m 0755 -o root -g root "$SRC/install/guard.sh" /opt/ibkr-gateway/guard.sh
install -m 0755 -o root -g root "$SRC/install/broker.py" /opt/ibkr-ro/broker.py
install -m 0644 -o root -g root "$SRC/install/ibkr-gateway.service" /etc/systemd/system/ibkr-gateway.service
install -m 0644 -o root -g root "$SRC/install/ibkr-ro-broker.service" /etc/systemd/system/ibkr-ro-broker.service

systemctl daemon-reload
systemctl enable --now ibkr-gateway.service ibkr-ro-broker.service
sleep 8
systemctl --no-pager --lines=3 status ibkr-gateway.service ibkr-ro-broker.service || true
echo
echo "Firewall chain:"
iptables -S IBKR_GUARD
