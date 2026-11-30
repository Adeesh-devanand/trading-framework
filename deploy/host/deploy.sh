#!/usr/bin/env bash
# Deploy one commit of this repo to /opt/trading-framework on trading-box. Run as ubuntu from the
# checkout in /home/ubuntu/trading-framework (its read-only deploy key fetches from GitHub):
#   bash deploy/host/deploy.sh [git-ref]          default: origin/main
#
# Layout (all root-owned, readable by every user, writable by none of the service users):
#   /opt/trading-framework/releases/<sha>/        git archive of that commit, plus REVISION
#   /opt/trading-framework/venvs/<req-hash>/      Python env built from that commit's requirements.txt
#   /opt/trading-framework/releases/<sha>/.venv   -> its env
#   /opt/trading-framework/current                -> the live release
# Rollback: bash deploy/host/deploy.sh <older sha>   (releases are kept; nothing is rebuilt if present)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
REF="${1:-origin/main}"
BASE=/opt/trading-framework

git -C "$REPO" fetch --prune --quiet origin
SHA="$(git -C "$REPO" rev-parse --verify "$REF^{commit}")"
REL="$BASE/releases/$SHA"

sudo install -d -m 0755 -o root -g root "$BASE" "$BASE/releases" "$BASE/venvs"
if [ ! -f "$REL/REVISION" ]; then
    TMP="$(sudo mktemp -d "$BASE/releases/.incoming.XXXXXX")"
    git -C "$REPO" archive --format=tar "$SHA" | sudo tar -x --no-same-owner -C "$TMP"
    echo "$SHA" | sudo tee "$TMP/REVISION" >/dev/null
    sudo chown -R root:root "$TMP"
    sudo chmod -R u+rwX,go+rX,go-w "$TMP"
    sudo rm -r "$REL" 2>/dev/null || true
    sudo mv -T "$TMP" "$REL"
fi

REQ="$(sha256sum "$REL/requirements.txt" | cut -c1-12)"
VENV="$BASE/venvs/$REQ"
if [ ! -x "$VENV/bin/python" ]; then
    sudo rm -r "$VENV.building" 2>/dev/null || true
    sudo python3 -m venv "$VENV.building"
    sudo "$VENV.building/bin/pip" install --quiet --upgrade pip
    sudo "$VENV.building/bin/pip" install --quiet -r "$REL/requirements.txt" pytest
    sudo mv -T "$VENV.building" "$VENV"
fi
sudo ln -sfn "$VENV" "$REL/.venv"
sudo ln -sfn "$REL" "$BASE/current.new"
sudo mv -T "$BASE/current.new" "$BASE/current"

# Units that run from /opt/trading-framework/current.
sudo install -m 0644 -o root -g root "$REL/ingest/discord/discord-poller.service" /etc/systemd/system/
sudo systemctl daemon-reload
if systemctl is-enabled --quiet discord-poller.service 2>/dev/null; then
    sudo systemctl restart discord-poller.service
fi

echo "live: $BASE/current -> $SHA ($(git -C "$REPO" log -1 --format=%s "$SHA"))"
echo "env:  $VENV"
