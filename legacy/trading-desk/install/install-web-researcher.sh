#!/bin/bash
# Install the web-only researcher agent used by the trading desk's catalyst step.
# Run from an SSM shell:
#   sudo bash /home/ec2-user/workplace/trading-desk/install/install-web-researcher.sh
set -euo pipefail
SRC=/home/ec2-user/workplace/trading-desk/install

# Root-owned so no agent can loosen the gate.
install -d -m 0755 -o root -g root /opt/desk-gates
install -m 0755 -o root -g root "$SRC/web_gate.py" /opt/desk-gates/web_gate.py

# Kiro Crew blocks agents from writing agent specs, so this step has to be done here.
install -m 0644 -o ec2-user -g ec2-user "$SRC/web-researcher.json" /home/ec2-user/.kiro/agents/web-researcher.json

echo "Installed:"
ls -l /opt/desk-gates/web_gate.py /home/ec2-user/.kiro/agents/web-researcher.json
