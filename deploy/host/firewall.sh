#!/usr/bin/env bash
# Only root, broker and ibkr-data may open connections to the IB Gateway API (docs/ARCHITECTURE.md
# section 6). Installed as /usr/local/sbin/trading-firewall and run by trading-firewall.service before
# ib-gateway.service. Idempotent: rebuilds its own chains and adds each jump once.
#   Rule 1  OUTPUT: new TCP to 127.0.0.0/8:4002 (docker-proxy) -> owner check
#   Rule 2  OUTPUT: new TCP to the container subnet:4004 (skipping the proxy) -> owner check
#   Rule 3  DOCKER-USER: nothing forwarded may open a connection into the container subnet
# Owner check: uid 0 (root, docker-proxy), broker, ibkr-data pass; everyone else gets a TCP reset.
set -euo pipefail

SUBNET=172.30.40.0/29         # pinned in deploy/ib-gateway/docker-compose.yml
ALLOW="broker ibkr-data"      # plus root

ipt() { iptables -w 10 "$@"; }
chain() { ipt -N "$1" 2>/dev/null || ipt -F "$1"; }
jump_once() { local c="$1"; shift; ipt -C "$c" "$@" 2>/dev/null || ipt -I "$c" 1 "$@"; }

for u in $ALLOW; do id -u "$u" >/dev/null; done   # fail (and keep the gateway down) if a user is missing

chain TRADING_GW
ipt -A TRADING_GW -m owner --uid-owner 0 -j RETURN
for u in $ALLOW; do ipt -A TRADING_GW -m owner --uid-owner "$u" -j RETURN; done
ipt -A TRADING_GW -p tcp -j REJECT --reject-with tcp-reset
jump_once OUTPUT -p tcp -d 127.0.0.0/8 --dport 4002 -m conntrack --ctstate NEW -j TRADING_GW
jump_once OUTPUT -p tcp -d "$SUBNET" --dport 4004 -m conntrack --ctstate NEW -j TRADING_GW

ipt -N DOCKER-USER 2>/dev/null || true             # Docker creates it too; it never flushes it
chain TRADING_FWD
ipt -A TRADING_FWD -d "$SUBNET" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
ipt -A TRADING_FWD -d "$SUBNET" -j DROP
jump_once DOCKER-USER -j TRADING_FWD

echo "trading-firewall: 4002/4004 limited to root $ALLOW; forwarding into $SUBNET dropped"
