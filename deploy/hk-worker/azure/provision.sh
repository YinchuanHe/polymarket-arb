#!/usr/bin/env bash
# Create the Hong Kong worker VM on Azure (East Asia). Safe to re-run: existing resources are kept.
# Requires: az login, and an SSH key at ~/.ssh/polytrading_hk_azure (created if missing).
set -euo pipefail

RG=polytrading-hk LOC=eastasia VM=polytrading-hk-worker
NSG=$VM-nsg IP=$VM-ip SIZE=${SIZE:-Standard_B2pts_v2}
IMAGE=Canonical:ubuntu-24_04-lts:server-arm64:latest
KEY=$HOME/.ssh/polytrading_hk_azure
TAGS=(project=polytrading mode=monitoring-only)

[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C polytrading-hk-azure -f "$KEY"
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
