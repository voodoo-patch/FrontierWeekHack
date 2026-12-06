#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! "$2" =~ ^pr-auto-merge-lab-[0-9a-f]{8}$ ]]; then
  echo "Usage: bash cleanup.sh <subscription-id> <pr-auto-merge-lab-group>" >&2
  exit 1
fi

purpose="$(az group show --subscription "$1" --name "$2" --query tags.purpose -o tsv)"
[[ "$purpose" == pr-auto-merge-lab ]] || { echo "Not a prototype resource group." >&2; exit 1; }
read -r -p "Delete all Azure resources in $2 (subscription $1)? Type the group name to confirm: " confirmation
if [[ "$confirmation" != "$2" ]]; then
  echo "Cancelled; no resources were deleted."
  exit 0
fi
az group delete --subscription "$1" --name "$2" --yes
