#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ ! -e "$root/.env" ]] || { echo "Refusing to overwrite $root/.env" >&2; exit 1; }
capacity="${MODEL_SKU_CAPACITY:-10}"
[[ "$capacity" =~ ^[1-9][0-9]*$ ]] || {
  echo "MODEL_SKU_CAPACITY must be a positive integer." >&2
  exit 1
}
suffix="$(openssl rand -hex 4)"
group="pr-auto-merge-lab-$suffix"
account="pr-merge-$suffix"
project="pr-auto-merge"
location="${LOCATION:-swedencentral}"
model="${MODEL_NAME:-gpt-5.4}"
deployment="${MODEL_DEPLOYMENT_NAME:-$model}"
subscription="$(az account show --query id -o tsv)"

printf 'Provisioning dedicated group %s in subscription %s\n' "$group" "$subscription"
az extension add --name application-insights --only-show-errors --output none
az group create --name "$group" --location "$location" --tags purpose=pr-auto-merge-lab --output none
az rest --method PUT \
  --url "https://management.azure.com/subscriptions/$subscription/resourceGroups/$group/providers/Microsoft.CognitiveServices/accounts/$account?api-version=2026-03-01" \
  --body "{\"kind\":\"AIServices\",\"sku\":{\"name\":\"S0\"},\"location\":\"$location\",\"identity\":{\"type\":\"SystemAssigned\"},\"properties\":{\"customSubDomainName\":\"$account\",\"allowProjectManagement\":true,\"disableLocalAuth\":true}}" \
  --output none
az resource wait --created --ids "/subscriptions/$subscription/resourceGroups/$group/providers/Microsoft.CognitiveServices/accounts/$account" \
  --api-version 2026-03-01 --timeout 360
az cognitiveservices account project create --name "$account" --resource-group "$group" \
  --project-name "$project" --location "$location" --output none
az cognitiveservices account deployment create --name "$account" --resource-group "$group" \
  --deployment-name "$deployment" --model-name "$model" \
  --model-version "${MODEL_VERSION:-2026-03-05}" --model-format OpenAI \
  --sku-capacity "$capacity" --sku-name GlobalStandard --output none || {
    status=$?
    printf 'Model deployment failed for %s / GlobalStandard in %s (requested %s units).\n' \
      "$model" "$location" "$capacity" >&2
    printf '%s\n' \
      "If Azure reported InsufficientQuota with zero units available, lowering capacity won't help." \
      "Reuse a project with an existing deployment or request quota. See Challenge 0 README." \
      "This run created $group in subscription $subscription; it was not deleted." >&2
    exit "$status"
  }
workspace="$(az monitor log-analytics workspace create --resource-group "$group" \
  --workspace-name "$account-logs" --location "$location" --query id -o tsv)"
az monitor app-insights component create --app "$account-insights" \
  --resource-group "$group" --location "$location" --workspace "$workspace" --output none
insights="$(az monitor app-insights component show --app "$account-insights" \
  --resource-group "$group" --query connectionString -o tsv)"
endpoint="$(az cognitiveservices account project show --name "$account" --resource-group "$group" \
  --project-name "$project" --query 'properties.endpoints."AI Foundry API"' -o tsv)"
[[ "$endpoint" == https://* && -n "$insights" ]] || {
  echo "Missing project endpoint or Application Insights connection string." >&2
  exit 1
}

umask 077
set -C
cat > "$root/.env" <<EOF
PROJECT_CONNECTION_STRING=$endpoint
MODEL_DEPLOYMENT_NAME=$deployment
APPLICATIONINSIGHTS_CONNECTION_STRING=$insights
AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true
OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false
EOF
printf 'Configuration written to %s/.env\nCleanup: bash cleanup.sh %s %s\n' "$root" "$subscription" "$group"
