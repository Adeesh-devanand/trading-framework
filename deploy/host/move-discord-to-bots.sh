#!/usr/bin/env bash
# One-time move of the Discord poller's data (token, webhook, state, history, Chrome profile) from
# ubuntu to bots, so the poller runs as bots (docs/ARCHITECTURE.md section 6). Run as root:
#   sudo bash deploy/host/move-discord-to-bots.sh
# Also copies the Alpaca/Finnhub key files for the data recorders, which run as bots too; ubuntu keeps
# its copy for experiments. Nothing is deleted: ~/.discord-watch is moved, not copied.
set -euo pipefail
SRC=/home/ubuntu/.discord-watch
DST=/home/bots/.discord-watch

id bots >/dev/null
systemctl stop discord-poller.service 2>/dev/null || true
if [ -d "$SRC" ] && [ ! -e "$DST" ]; then
    mv "$SRC" "$DST"
fi
chown -R bots:bots "$DST"
chmod 0700 "$DST"

if [ -d /home/ubuntu/.trading-desk-secrets ] && [ ! -e /home/bots/.trading-desk-secrets ]; then
    cp -a /home/ubuntu/.trading-desk-secrets /home/bots/.trading-desk-secrets
    chown -R bots:bots /home/bots/.trading-desk-secrets
    chmod 0700 /home/bots/.trading-desk-secrets
    chmod 0600 /home/bots/.trading-desk-secrets/*
fi
ls -ld "$DST" /home/bots/.trading-desk-secrets
