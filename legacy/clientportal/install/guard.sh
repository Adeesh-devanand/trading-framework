#!/bin/bash
# Firewall guard for the IBKR gateway port. Runs as root before the gateway starts.
# Only root (the SSM port-forward used to log in) and the read-only broker user
# (ibkrro) may open connections to port 5000 on this machine. Everyone else,
# including ec2-user and every agent, gets a TCP reset. Remote hosts are dropped.
set -euo pipefail
RO_UID="$(id -u ibkrro)"
LOGIN_UID="$(id -u ibkrlogin 2>/dev/null || true)"
TRADE_UID="$(id -u ibkrtrade 2>/dev/null || true)"   # paper-only trade broker
for T in iptables ip6tables; do
  command -v "$T" >/dev/null 2>&1 || continue
  "$T" -N IBKR_GUARD 2>/dev/null || "$T" -F IBKR_GUARD
  "$T" -A IBKR_GUARD -m owner --uid-owner 0 -j RETURN
  "$T" -A IBKR_GUARD -m owner --uid-owner "$RO_UID" -j RETURN
  if [ -n "$LOGIN_UID" ]; then
    "$T" -A IBKR_GUARD -m owner --uid-owner "$LOGIN_UID" -j RETURN
  fi
  if [ -n "$TRADE_UID" ]; then
    "$T" -A IBKR_GUARD -m owner --uid-owner "$TRADE_UID" -j RETURN
  fi
  "$T" -A IBKR_GUARD -p tcp -j REJECT --reject-with tcp-reset
  "$T" -C OUTPUT -p tcp --dport 5000 -m addrtype --dst-type LOCAL -j IBKR_GUARD 2>/dev/null \
    || "$T" -I OUTPUT 1 -p tcp --dport 5000 -m addrtype --dst-type LOCAL -j IBKR_GUARD
  "$T" -C INPUT -p tcp --dport 5000 ! -i lo -j DROP 2>/dev/null \
    || "$T" -I INPUT 1 -p tcp --dport 5000 ! -i lo -j DROP
done
