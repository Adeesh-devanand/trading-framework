#!/bin/bash
# Install automatic PAPER login for the IBKR gateway. Run from an SSM shell:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/setup-autologin.sh
# You will be asked for the paper username and password. They are written to
# /etc/ibkr-paper/credentials (readable only by root and ibkrlogin) and never echoed.
set -euo pipefail
SRC=/home/ec2-user/workplace/ibkr-gateway/install

id ibkrlogin >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin ibkrlogin

echo "== Installing Chromium system libraries"
dnf install -y -q atk at-spi2-atk cups-libs libdrm libxkbcommon libXcomposite libXdamage \
  libXfixes libXrandr libXext libX11 libxcb mesa-libgbm pango cairo alsa-lib nss nspr

echo "== Installing Playwright into /opt/ibkr-login"
mkdir -p /opt/ibkr-login
if [ ! -x /opt/ibkr-login/venv/bin/python ]; then
  python3 -m venv /opt/ibkr-login/venv
fi
/opt/ibkr-login/venv/bin/pip install -q --upgrade pip playwright
PLAYWRIGHT_BROWSERS_PATH=/opt/ibkr-login/browsers /opt/ibkr-login/venv/bin/playwright install chromium
install -m 0755 -o root -g root "$SRC/paper_login.py" /opt/ibkr-login/paper_login.py
chown -R root:root /opt/ibkr-login
chmod -R go-w /opt/ibkr-login

echo "== Paper credentials"
mkdir -p /etc/ibkr-paper
chown root:ibkrlogin /etc/ibkr-paper
chmod 0750 /etc/ibkr-paper
if [ -s /etc/ibkr-paper/credentials ] && [ "${1:-}" != "--reset-credentials" ]; then
  echo "Credentials file already exists; keeping it (rerun with --reset-credentials to replace)."
else
  read -r -p "Paper username: " PU
  read -r -s -p "Paper password: " PP; echo
  umask 077
  printf 'IBKR_PAPER_USER=%s\nIBKR_PAPER_PASS=%s\n' "$PU" "$PP" > /etc/ibkr-paper/credentials
  unset PP
  chown root:ibkrlogin /etc/ibkr-paper/credentials
  chmod 0640 /etc/ibkr-paper/credentials
fi

echo "== Updating firewall guard to allow ibkrlogin"
install -m 0755 -o root -g root "$SRC/guard.sh" /opt/ibkr-gateway/guard.sh
/opt/ibkr-gateway/guard.sh

install -m 0644 -o root -g root "$SRC/ibkr-paper-login.service" /etc/systemd/system/ibkr-paper-login.service
install -m 0644 -o root -g root "$SRC/ibkr-paper-login.timer" /etc/systemd/system/ibkr-paper-login.timer
systemctl daemon-reload
systemctl enable --now ibkr-paper-login.timer

echo
echo "Firewall chain:"
iptables -S IBKR_GUARD
echo
echo "Timer:"
systemctl list-timers ibkr-paper-login.timer --no-pager
echo
echo "To test: log out, then trigger one attempt and read its log:"
echo "  curl -sk -X POST -H 'Content-Type: application/json' -d '{}' https://127.0.0.1:5000/v1/api/logout >/dev/null"
echo "  systemctl start ibkr-paper-login.service; journalctl -u ibkr-paper-login -n 20 --no-pager"
