#!/usr/bin/env bash
# Verify the trading-box firewall and user separation (docs/ARCHITECTURE.md section 6). Run as root:
#   sudo bash deploy/checks/check_firewall.sh
# Allowed users must complete the TWS API handshake (server version reply; no client id is sent, so no
# session is opened). Everyone else must get a TCP reset, both on 127.0.0.1:4002 and directly on the
# container's 4004. Exit status is the number of failed checks.
set -uo pipefail
FAIL=0
pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAIL=$((FAIL + 1)); }

CT_IP="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' trading-ib-gateway-1 2>/dev/null)"
case "$CT_IP" in 172.30.40.*) pass "container on pinned subnet ($CT_IP)";; *) fail "container address '$CT_IP' not in 172.30.40.0/29";; esac

PROBE='
import socket, struct, sys
s = socket.socket(); s.settimeout(8)
try:
    s.connect((sys.argv[1], int(sys.argv[2])))
except ConnectionRefusedError:
    print("refused"); sys.exit()
except Exception as e:
    print("error:" + type(e).__name__); sys.exit()
v = b"v100..187"
s.sendall(b"API\x00" + struct.pack(">I", len(v)) + v)
try:
    data = s.recv(64)
except Exception as e:
    print("open-no-reply:" + type(e).__name__); sys.exit()
print("handshake" if len(data) > 4 else "open-no-reply")
'
probe() {   # user host port expected
    local got
    got="$(runuser -u "$1" -- /usr/bin/python3 -c "$PROBE" "$2" "$3" 2>&1 | tail -1)"
    if [ "$got" = "$4" ]; then pass "$1 -> $2:$3 $got"; else fail "$1 -> $2:$3 expected $4, got $got"; fi
}

for u in root broker ibkr-data; do probe "$u" 127.0.0.1 4002 handshake; done
for u in bots observer ubuntu; do probe "$u" 127.0.0.1 4002 refused; done
if [ -n "$CT_IP" ]; then
    probe root "$CT_IP" 4004 handshake
    for u in bots observer ubuntu; do probe "$u" "$CT_IP" 4004 refused; done
fi

for u in broker bots observer; do
    if id -nG "$u" | tr ' ' '\n' | grep -qxE 'sudo|docker|admin|lxd'; then fail "$u in a privileged group"; else pass "$u has no sudo/docker"; fi
done
runuser -u observer -- test -w /opt/trading-framework/current/ && fail "observer can write the live code" || pass "observer cannot write the live code"
runuser -u bots -- test -w /opt/trading-framework/current/ && fail "bots can write the live code" || pass "bots cannot write the live code"
runuser -u bots -- test -r /var/lib/trading/account/. && fail "bots can read the account dir" || pass "bots cannot read the account dir"
runuser -u observer -- test -r /var/lib/trading/account/. && pass "observer can read the account dir" || fail "observer cannot read the account dir"
runuser -u observer -- test -w /var/lib/trading/account/. && fail "observer can write the account dir" || pass "observer cannot write the account dir"
runuser -u observer -- test -r /home/bots/.discord-watch/token && fail "observer can read the Discord token" || pass "observer cannot read the Discord token"
runuser -u observer -- journalctl -n1 -q --no-pager -u ib-gateway 2>/dev/null | grep -q . && pass "observer can read the journal" || fail "observer cannot read the journal"
systemctl is-enabled --quiet trading-firewall.service && pass "trading-firewall.service enabled" || fail "trading-firewall.service not enabled"
systemctl show -p Requires --value ib-gateway.service | grep -qw trading-firewall.service \
    && pass "ib-gateway.service requires the firewall" || fail "ib-gateway.service does not require the firewall"

echo "$FAIL failed"
exit "$FAIL"
