#!/bin/bash
# Install the read-only ibkr-analyst agent. Run from an SSM shell:
#   sudo bash /home/ec2-user/workplace/ibkr-gateway/install/install-agent.sh
set -euo pipefail
SRC=/home/ec2-user/workplace/ibkr-gateway

# Root-owned so no agent can swap the server or the gate the analyst runs.
install -m 0755 -o root -g root "$SRC/ibkr_ro_mcp.py" /opt/ibkr-ro/ibkr_ro_mcp.py
install -m 0755 -o root -g root "$SRC/install/analyst_gate.py" /opt/ibkr-ro/analyst_gate.py

# Kiro Crew blocks agents from writing agent specs, so this step has to be done here.
install -m 0644 -o ec2-user -g ec2-user "$SRC/install/ibkr-analyst.json" /home/ec2-user/.kiro/agents/ibkr-analyst.json

echo "Installed:"
ls -l /opt/ibkr-ro/ibkr_ro_mcp.py /opt/ibkr-ro/analyst_gate.py /home/ec2-user/.kiro/agents/ibkr-analyst.json
