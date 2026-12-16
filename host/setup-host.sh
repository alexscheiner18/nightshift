#!/usr/bin/env bash
# One-time host setup for RE Bench. Run on homeserver as alex:  ./host/setup-host.sh
# Applies Ollama resource limits. Needs sudo once. Safe to re-run.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

sudo install -d /etc/systemd/system/ollama.service.d
sudo install -m 644 50-rebench.conf /etc/systemd/system/ollama.service.d/50-rebench.conf
sudo systemctl daemon-reload
sudo systemctl restart ollama

echo "Ollama limits now:"
systemctl show ollama -p MemoryHigh,MemoryMax,CPUQuotaPerSecUSec,CPUWeight,IOWeight,OOMScoreAdjust
for _ in $(seq 30); do curl -sf http://127.0.0.1:11434/api/version && echo && break; sleep 1; done
