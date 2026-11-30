#!/usr/bin/env bash
# Install the read-only IBKR broker and the ibkr-analyst SSH entry point on trading-box. Run as root:
#   sudo bash deploy/ibkr-ro/install.sh /path/to/ibkr_analyst_ed25519.pub
# Uninstall: deploy/ibkr-ro/uninstall.sh
set -euo pipefail
PUBKEY_FILE="${1:?usage: install.sh <analyst public key file>}"
SRC="$(cd "$(dirname "$0")" && pwd)"

KEY=$(grep -E '^ssh-ed25519 [A-Za-z0-9+/=]+' "$PUBKEY_FILE" | head -1 | awk '{print $1" "$2}')
[ -n "$KEY" ] || { echo "no ssh-ed25519 key in $PUBKEY_FILE" >&2; exit 1; }

id ibkr-ro >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/ibkr-ro --shell /bin/sh ibkr-ro

install -d -m 0755 -o root -g root /opt/ibkr-ro
[ -x /opt/ibkr-ro/venv/bin/python ] || python3 -m venv /opt/ibkr-ro/venv
/opt/ibkr-ro/venv/bin/pip -q install 'ib_async==2.1.0'
install -m 0755 -o root -g root "$SRC/broker.py" "$SRC/ro_mcp.py" /opt/ibkr-ro/
install -m 0644 -o root -g root "$SRC/ibkr-ro-broker.service" /etc/systemd/system/

# The analyst key may only start ro_mcp.py: no shell, no tty, no forwarding. Root owns the key file.
install -d -m 0755 -o root -g root /etc/ssh/ibkr-ro
printf 'restrict,command="/usr/bin/python3 /opt/ibkr-ro/ro_mcp.py" %s ibkr-analyst\n' "$KEY" \
  > /etc/ssh/ibkr-ro/authorized_keys
chmod 0644 /etc/ssh/ibkr-ro/authorized_keys
cat > /etc/ssh/sshd_config.d/60-ibkr-ro.conf <<'EOF'
Match User ibkr-ro
    AuthorizedKeysFile /etc/ssh/ibkr-ro/authorized_keys
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
EOF
sshd -t
systemctl reload ssh

systemctl daemon-reload
systemctl enable --now ibkr-ro-broker.service
sleep 3
systemctl --no-pager --lines=5 status ibkr-ro-broker.service || true
