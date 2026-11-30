#!/usr/bin/env bash
# Trading-box users and directories (docs/ARCHITECTURE.md section 6). Idempotent. Run as root:
#   sudo bash deploy/host/setup-users.sh
#
#   broker    runs the account layer; with root and ibkr-data, the only users the firewall lets reach 4002
#   bots      runs bots, preprocessors and data recorders (Discord poller); no gateway access
#   observer  what KiroCrew agents SSH in as: reads logs, the audit log and run output; changes nothing
# None of them gets sudo or Docker. The observer's SSH key file is root-owned, so it cannot add keys.
set -euo pipefail

getent group trading-ro >/dev/null || groupadd --system trading-ro

id broker >/dev/null 2>&1 || useradd --system --home-dir /var/lib/trading/account --no-create-home \
    --shell /usr/sbin/nologin broker
id bots >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/bots --shell /usr/sbin/nologin bots
id observer >/dev/null 2>&1 || useradd --create-home --home-dir /home/observer --shell /bin/bash observer
usermod -aG systemd-journal,adm,trading-ro observer
chmod 0700 /home/bots
chmod 0750 /home/observer

install -d -m 0755 -o root -g root /var/lib/trading
install -d -m 0750 -o broker -g trading-ro /var/lib/trading/account   # audit log and HALT file
install -d -m 0750 -o bots -g trading-ro /var/lib/trading/data        # data store
install -d -m 0750 -o bots -g trading-ro /var/lib/trading/runs        # bot run output

# observer gets the KiroCrew box's key (the same key ubuntu has today).
KEY="$(grep -m1 ' kirocrew-to-trading-box$' /home/ubuntu/.ssh/authorized_keys || true)"
if [ -n "$KEY" ]; then
    install -d -m 0750 -o root -g observer /home/observer/.ssh
    printf '%s\n' "$KEY" > /home/observer/.ssh/authorized_keys
    chown root:observer /home/observer/.ssh/authorized_keys
    chmod 0640 /home/observer/.ssh/authorized_keys
else
    echo "WARNING: no kirocrew-to-trading-box key in /home/ubuntu/.ssh/authorized_keys; observer has no SSH key" >&2
fi

for u in broker bots observer; do
    if id -nG "$u" | tr ' ' '\n' | grep -qxE 'sudo|docker|admin|lxd'; then
        echo "ERROR: $u is in a privileged group: $(id -nG "$u")" >&2
        exit 1
    fi
done
echo "users ready: $(id broker) | $(id bots) | $(id observer)"
