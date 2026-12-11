#!/usr/bin/env bash
# Create a worker VM on Azure. Safe to re-run: existing resources are kept.
#   deploy/hk-worker/azure/provision.sh              # the Hong Kong worker (East Asia), for polymarket.com
#   WORKER=us deploy/hk-worker/azure/provision.sh    # the US worker (North Central US), for Polymarket US
# Requires: az login. Each worker has its own SSH key, created if missing.
set -euo pipefail

case "${WORKER:-hk}" in
    hk) RG=polytrading-hk LOC=eastasia VM=polytrading-hk-worker SIZE=${SIZE:-Standard_B2pts_v2} ;;
    # Polymarket US answers from Northern Virginia, but East US and East US 2 offer this subscription no B-series
    # (their smallest Arm size, D1pls_v7, costs five times as much). North Central US is the nearest US region with it.
    us) RG=polytrading-us-ncus LOC=northcentralus VM=polytrading-us-worker SIZE=${SIZE:-Standard_B2pts_v2} ;;
    *) echo "WORKER must be hk or us" >&2; exit 2 ;;
esac
NSG=$VM-nsg IP=$VM-ip
IMAGE=Canonical:ubuntu-24_04-lts:server-arm64:latest
KEY=$HOME/.ssh/polytrading_${WORKER:-hk}_azure
TAGS=(project=polytrading mode=monitoring-only)

[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C "polytrading-${WORKER:-hk}-azure" -f "$KEY"
ADMIN_IP=$(curl -4 --noproxy '*' -fsS --max-time 15 https://checkip.amazonaws.com | tr -d '[:space:]')

az provider register -n Microsoft.Compute -o none
az provider register -n Microsoft.Network -o none
az group create -n $RG -l $LOC --tags "${TAGS[@]}" -o none
az network nsg show -g $RG -n $NSG -o none 2>/dev/null || az network nsg create -g $RG -n $NSG -l $LOC --tags "${TAGS[@]}" -o none
az network nsg rule create -g $RG --nsg-name $NSG -n ssh-from-admin --priority 100 --access Allow --direction Inbound \
    --protocol Tcp --source-address-prefixes "$ADMIN_IP/32" --destination-port-ranges 22 -o none
az network public-ip show -g $RG -n $IP -o none 2>/dev/null || \
    az network public-ip create -g $RG -n $IP -l $LOC --sku Standard --allocation-method Static --version IPv4 --tags "${TAGS[@]}" -o none
az vm show -g $RG -n $VM -o none 2>/dev/null || az vm create -g $RG -n $VM -l $LOC --image $IMAGE --size "$SIZE" \
    --admin-username polyadmin --ssh-key-values "$KEY.pub" --authentication-type ssh \
    --public-ip-address $IP --nsg $NSG --os-disk-size-gb 32 --storage-sku StandardSSD_LRS \
    --os-disk-delete-option Delete --nic-delete-option Delete --tags "${TAGS[@]}" -o none
echo "$VM running at $(az network public-ip show -g $RG -n $IP --query ipAddress -o tsv); SSH allowed from $ADMIN_IP only."
