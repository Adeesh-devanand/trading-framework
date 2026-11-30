#!/bin/bash
# Roll back the cutover: restart the Client Portal gateway, its paper auto-login and both brokers on the
# KiroCrew box. Stop IB Gateway on the trading host FIRST (sudo systemctl stop ib-gateway), or the two
# logins will keep knocking each other off. Run from an SSM shell on the KiroCrew box:
#   sudo bash /home/ec2-user/workplace/backtest/deploy/kirocrew-box/rollback.sh
set -euo pipefail
systemctl enable --now ibkr-gateway.service ibkr-ro-broker.service ibkr-trade-broker.service
systemctl enable --now ibkr-paper-login.timer
sleep 5
systemctl --no-pager --plain list-units --all 'ibkr-*' || true
echo
echo "Client Portal restarted. The auto-login timer logs the paper account in within about 5 minutes."
