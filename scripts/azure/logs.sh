#!/usr/bin/env bash
# Follow live logs from the VM (good to have open for judges).  bash scripts/azure/logs.sh
# Other handy commands over the same SSH:  bash scripts/azure/logs.sh sqlite   -> SQL shell on the live DB
set -euo pipefail
cd "$(dirname "$0")/../.."
IP="${AZ_VM_IP:-$(cat .azure/vm_ip)}"
SSH="ssh -t -i $HOME/.ssh/spacerace_azure azureuser@$IP"
if [ "${1:-}" = "sqlite" ]; then
  $SSH 'sqlite3 -header -column "file:/opt/ground-segment/data/ground_segment.db?mode=ro"'
else
  $SSH 'cd /opt/ground-segment && docker compose logs -f --tail 100'
fi
