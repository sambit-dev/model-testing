#!/usr/bin/env bash
# Deletes the whole resource group (cluster, disks, public IPs). Irreversible.
set -euo pipefail
cd "$(dirname "$0")"
source ./config.env
read -r -p "Delete resource group '$RESOURCE_GROUP' and everything in it? (yes/no) " ans
[[ "$ans" == "yes" ]] || { echo "Aborted."; exit 1; }
az group delete -n "$RESOURCE_GROUP" --yes --no-wait
echo "Deletion started."
