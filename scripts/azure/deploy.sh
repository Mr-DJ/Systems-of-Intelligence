#!/usr/bin/env bash
# Copy the current code + .env to the VM and (re)start the container. Use it for every update.
#   bash scripts/azure/deploy.sh
# The database in /opt/ground-segment/data is never touched, so history survives redeploys.
set -euo pipefail
cd "$(dirname "$0")/../.."
IP="${AZ_VM_IP:-$(cat .azure/vm_ip 2>/dev/null || true)}"
[ -n "$IP" ] || { echo "No VM IP. Run scripts/azure/create_vm.sh first (or set AZ_VM_IP)."; exit 1; }
[ -f .env ] || { echo "No .env. Copy .env.example to .env and fill it in."; exit 1; }
KEY="$HOME/.ssh/spacerace_azure"
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 azureuser@$IP"

echo "Waiting for Docker on $IP..."
for _ in $(seq 1 40); do $SSH 'command -v docker >/dev/null && docker info >/dev/null 2>&1' && break; sleep 6; done

rsync -az --delete -e "ssh -i $KEY -o StrictHostKeyChecking=accept-new" \
  --exclude .git --exclude .venv --exclude data --exclude '*.db*' --exclude .azure \
  --exclude spacerace-docs --exclude site-docs --exclude __pycache__ \
  ./ "azureuser@$IP:/opt/ground-segment/"
$SSH 'chmod 600 /opt/ground-segment/.env && cd /opt/ground-segment && docker compose up -d --build 2>&1 | tail -3'

sleep 5
echo "Status: http://$IP:8080/status"
curl -fsS --max-time 10 "http://$IP:8080/status" | jq '{healthy, services, last_tick, last_seq, cash}' || echo "(not answering yet; check: bash scripts/azure/logs.sh)"
