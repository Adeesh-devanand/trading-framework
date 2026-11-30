#!/bin/bash
# Trading host bootstrap. Runs once as root from EC2 user data (deploy/aws/launch.sh passes it).
# Can be rerun by hand: sudo bash /opt/trading-framework/deploy/host/bootstrap.sh
# Installs Docker + the compose plugin, Python 3.12, git and jq; creates the unprivileged "trader" user
# that runs the framework, and /etc/trading for secrets written at service start. It does not fetch the
# repo: the repo is private, so its deploy key is generated here and added on GitHub by hand.
set -euo pipefail
exec > >(tee -a /var/log/trading-bootstrap.log) 2>&1
echo "bootstrap start $(date -u +%FT%TZ)"

COMPOSE_VERSION=v5.8.1
ARCH=$(uname -m)   # aarch64 or x86_64

dnf -y -q update
dnf -y -q install docker git jq python3.12 python3.12-pip
systemctl enable --now docker

mkdir -p /usr/local/lib/docker/cli-plugins
if [ ! -x /usr/local/lib/docker/cli-plugins/docker-compose ]; then
  base="https://github.com/docker/compose/releases/download/$COMPOSE_VERSION/docker-compose-linux-$ARCH"
  curl -fsSL "$base" -o /tmp/docker-compose
  curl -fsSL "$base.sha256" -o /tmp/docker-compose.sha256
  (cd /tmp && echo "$(cut -d' ' -f1 docker-compose.sha256)  docker-compose" | sha256sum -c -)
  install -m 0755 /tmp/docker-compose /usr/local/lib/docker/cli-plugins/docker-compose
  rm -f /tmp/docker-compose /tmp/docker-compose.sha256
fi
docker compose version

# Unprivileged runtime user. Not in the docker group (that group is root-equivalent).
id trader >/dev/null 2>&1 || useradd --create-home --shell /bin/bash trader
install -d -m 0700 -o root -g root /etc/trading     # IB Gateway secrets, written at service start
install -d -m 0755 -o trader -g trader /opt/trading-framework /srv/trading /srv/trading/data /srv/trading/runs

# Deploy key for the private GitHub repo (read-only on GitHub's side).
if [ ! -f /home/trader/.ssh/id_ed25519 ]; then
  sudo -u trader mkdir -p -m 700 /home/trader/.ssh
  sudo -u trader ssh-keygen -q -t ed25519 -N "" -C "trading-host deploy key" -f /home/trader/.ssh/id_ed25519
  sudo -u trader sh -c 'ssh-keyscan -t ed25519 github.com >> /home/trader/.ssh/known_hosts 2>/dev/null'
fi
echo "Deploy key (add on GitHub as a read-only deploy key): /home/trader/.ssh/id_ed25519.pub"
echo "bootstrap done $(date -u +%FT%TZ)"
