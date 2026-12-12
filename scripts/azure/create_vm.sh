#!/usr/bin/env bash
# Create ONE small Azure VM that runs the ground segment in Docker. Run once (Dev 1), after `az login`.
#   bash scripts/azure/create_vm.sh
# Cost: Standard_B2s is roughly $0.04/hour (about $1 for the day). Delete it afterwards: scripts/azure/destroy_vm.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

RG="${AZ_RG:-hack-rg}"
LOC="${AZ_LOCATION:-westus2}"          # close to Mountain View
VM="${AZ_VM:-ground-segment-vm}"
SIZE="${AZ_SIZE:-Standard_B2s}"        # 2 vCPU, 4 GiB: plenty for ingestor + daemon + sim sweeps
KEY="$HOME/.ssh/spacerace_azure"

az account show --query '{subscription:name, user:user.name}' -o table
[ -f "$KEY" ] || ssh-keygen -t ed25519 -N "" -f "$KEY" -C "spacerace-azure" >/dev/null

if az group show -n "$RG" >/dev/null 2>&1; then
  LOC=$(az group show -n "$RG" --query location -o tsv)
  echo "Using existing resource group $RG ($LOC)"
else
  az group create -n "$RG" -l "$LOC" -o none
  echo "Created resource group $RG ($LOC)"
fi

MYIP=$(curl -fsS https://api.ipify.org)
echo "Creating $VM ($SIZE) in $LOC; SSH allowed only from $MYIP"
az vm create -g "$RG" -n "$VM" --image Ubuntu2404 --size "$SIZE" \
  --admin-username azureuser --ssh-key-values "$KEY.pub" \
  --public-ip-sku Standard --nsg-rule NONE \
  --os-disk-size-gb 32 --storage-sku StandardSSD_LRS \
  --custom-data scripts/azure/cloud-init.yaml -o none

NSG=$(az network nsg list -g "$RG" --query "[?contains(name, '$VM')].name | [0]" -o tsv)
az network nsg rule create -g "$RG" --nsg-name "$NSG" -n ssh-from-me --priority 1000 \
  --access Allow --protocol Tcp --direction Inbound --destination-port-ranges 22 \
  --source-address-prefixes "$MYIP/32" -o none
az network nsg rule create -g "$RG" --nsg-name "$NSG" -n status-public --priority 1010 \
  --access Allow --protocol Tcp --direction Inbound --destination-port-ranges 8080 -o none

IP=$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)
mkdir -p .azure && echo "$IP" > .azure/vm_ip
echo
echo "VM ready at $IP (Docker installs in the background for ~2 minutes)."
echo "Next: bash scripts/azure/deploy.sh"
