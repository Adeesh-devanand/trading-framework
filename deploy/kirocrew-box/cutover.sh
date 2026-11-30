#!/bin/bash
# Phase 2 cutover on the KiroCrew box: stop the Client Portal gateway so IB Gateway on the trading host
# can hold the paper login (IBKR allows one session per username). Run from an SSM shell on the
# KiroCrew box:   sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/cutover.sh
# Undo with rollback.sh in the same folder. Nothing is uninstalled; services are only stopped and disabled.
set -euo pipefail
units="ibkr-paper-login.timer ibkr-paper-login.service ibkr-gateway.service ibkr-ro-broker.service ibkr-trade-broker.service"
for u in $units; do
  if systemctl list-unit-files "$u" >/dev/null 2>&1; then
    systemctl disable --now "$u" 2>/dev/null || true
  fi
done
systemctl --no-pager --plain list-units --all 'ibkr-*' || true
echo
echo "Client Portal stopped. The ibkr-analyst and ibkr-paper-trader agents have no broker until Phase 4."
