#!/usr/bin/env bash
# After the event: download the database, then delete the VM and everything created with it.
#   bash scripts/azure/destroy_vm.sh
# Deletes only resources whose name contains the VM name; the resource group itself is kept.
set -euo pipefail
cd "$(dirname "$0")/../.."
RG="${AZ_RG:-hack-rg}"; VM="${AZ_VM:-ground-segment-vm}"
IP="$(cat .azure/vm_ip 2>/dev/null || true)"
if [ -n "$IP" ]; then
  mkdir -p data
  scp -i "$HOME/.ssh/spacerace_azure" "azureuser@$IP:/opt/ground-segment/data/ground_segment.db" "data/ground_segment_final.db" \
    && echo "Saved data/ground_segment_final.db"
fi
echo "This permanently deletes these resources in $RG:"
az resource list -g "$RG" --query "[?contains(name, '$VM')].{name:name, type:type}" -o table
read -rp "Type DELETE to continue: " ok
[ "$ok" = "DELETE" ] || { echo "Cancelled."; exit 1; }
az vm delete -g "$RG" -n "$VM" --yes
for id in $(az resource list -g "$RG" --query "[?contains(name, '$VM')].id" -o tsv); do az resource delete --ids "$id" || true; done
rm -f .azure/vm_ip
echo "Deleted."
