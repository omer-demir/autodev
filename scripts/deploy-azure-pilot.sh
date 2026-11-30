#!/usr/bin/env bash
set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if (( $# > 1 )) || [[ "${1:-}" != "" && "${1:-}" != "--prepare" && "${1:-}" != "--provision-foundry" ]]; then
  echo "Usage: bash scripts/deploy-azure-pilot.sh [--prepare|--provision-foundry]" >&2
  exit 1
fi

export AUTODEV_AZURE_LOCATION="${AUTODEV_AZURE_LOCATION:-eastus2}"
export AUTODEV_AZURE_PREFIX="${AUTODEV_AZURE_PREFIX:-autodev-pilot}"
export AUTODEV_AZURE_RESOURCE_GROUP="${AUTODEV_AZURE_RESOURCE_GROUP:-$AUTODEV_AZURE_PREFIX}"
export AUTODEV_VM_SIZE="${AUTODEV_VM_SIZE:-Standard_D2as_v7}"
export AUTODEV_AZURE_DNS_LABEL="${AUTODEV_AZURE_DNS_LABEL:-}"
export AUTODEV_CUSTOM_DOMAIN="${AUTODEV_CUSTOM_DOMAIN:-}"
export AUTODEV_FOUNDRY_MODELS="${AUTODEV_FOUNDRY_MODELS:-${AUTODEV_FOUNDRY_DEFAULT_MODEL:-}}"
export AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT="${AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT:-}"
export AUTODEV_FOUNDRY_REASONING_SUMMARY="${AUTODEV_FOUNDRY_REASONING_SUMMARY:-}"
export AUTODEV_MODEL_PRICING_JSON="${AUTODEV_MODEL_PRICING_JSON:-"{}"}"
export AUTODEV_FOUNDRY_MODE="${AUTODEV_FOUNDRY_MODE:-new}"
export AUTODEV_FOUNDRY_LOCATION="${AUTODEV_FOUNDRY_LOCATION:-$AUTODEV_AZURE_LOCATION}"

for tool in az jq curl; do
  command -v "$tool" >/dev/null || { echo "Install $tool before deploying." >&2; exit 1; }
done

if [[ ! "$AUTODEV_AZURE_PREFIX" =~ ^[a-z][a-z0-9-]{4,17}$ ]]; then
  echo "AUTODEV_AZURE_PREFIX must be 5-18 lowercase letters, digits, or hyphens." >&2
  exit 1
fi
if [[ -n "$AUTODEV_CUSTOM_DOMAIN" &&
      ! "$AUTODEV_CUSTOM_DOMAIN" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]]; then
  echo "AUTODEV_CUSTOM_DOMAIN must be a hostname without a scheme or path." >&2
  exit 1
fi
if [[ -n "$AUTODEV_AZURE_DNS_LABEL" &&
      ! "$AUTODEV_AZURE_DNS_LABEL" =~ ^[a-z][a-z0-9-]{1,61}[a-z0-9]$ ]]; then
  echo "AUTODEV_AZURE_DNS_LABEL must be 3-63 lowercase letters, digits, or hyphens, starting with a letter and ending with a letter or digit." >&2
  exit 1
fi

deployment_output() {
  az deployment group show --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "$1" --query "properties.outputs.$2.value" --output tsv
}

provision_foundry() {
  local catalog unavailable outputs
  az bicep version >/dev/null
  az provider register --namespace Microsoft.CognitiveServices --wait --output none
  catalog="$(az cognitiveservices model list --location "$AUTODEV_FOUNDRY_LOCATION" --output json)"
  unavailable="$(jq -r --slurpfile config infra/azure/pilot/foundry-models.json '
    $config[0].deployments[] as $requested |
    select(any(.[];
      .kind == "AIServices" and
      .model.format == $requested.format and
      .model.name == $requested.model and
      .model.version == $requested.version and
      any(.model.skus[]?; .name == $requested.sku)
    ) | not) |
    "\($requested.name): \($requested.format)/\($requested.model)/\($requested.version), \($requested.sku)"
  ' <<<"$catalog")"
  if [[ -n "$unavailable" ]]; then
    printf 'Requested models are unavailable in %s:\n%s\nReview infra/azure/pilot/foundry-models.json before deploying.\n' \
      "$AUTODEV_FOUNDRY_LOCATION" "$unavailable" >&2
    return 1
  fi
  az group create --name "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --location "$AUTODEV_AZURE_LOCATION" --output none
  az deployment group what-if --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --parameters infra/azure/pilot-foundry.bicepparam
  az deployment group create --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-foundry" \
    --parameters infra/azure/pilot-foundry.bicepparam --output none
  outputs="$(az deployment group show --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-foundry" --query properties.outputs --output json)"
  if ! jq -e 'all(
    .accountName.value, .accountResourceGroup.value, .accountSubscriptionId.value,
    .responsesEndpoint.value, .defaultModel.value, .responsesModels.value;
    type == "string" and length > 0
  )' <<<"$outputs" >/dev/null; then
    echo "Azure did not return complete pilot Foundry outputs; refusing to reuse old account settings." >&2
    return 1
  fi
  export AUTODEV_FOUNDRY_ACCOUNT_NAME AUTODEV_FOUNDRY_RESOURCE_GROUP AUTODEV_FOUNDRY_SUBSCRIPTION_ID
  export AUTODEV_FOUNDRY_RESPONSES_ENDPOINT AUTODEV_FOUNDRY_DEFAULT_MODEL AUTODEV_FOUNDRY_MODELS
  AUTODEV_FOUNDRY_ACCOUNT_NAME="$(jq -er '.accountName.value' <<<"$outputs")"
  AUTODEV_FOUNDRY_RESOURCE_GROUP="$(jq -er '.accountResourceGroup.value' <<<"$outputs")"
  AUTODEV_FOUNDRY_SUBSCRIPTION_ID="$(jq -er '.accountSubscriptionId.value' <<<"$outputs")"
  AUTODEV_FOUNDRY_RESPONSES_ENDPOINT="$(jq -er '.responsesEndpoint.value' <<<"$outputs")"
  AUTODEV_FOUNDRY_DEFAULT_MODEL="$(jq -er '.defaultModel.value' <<<"$outputs")"
  AUTODEV_FOUNDRY_MODELS="$(jq -er '.responsesModels.value' <<<"$outputs")"
  export AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT=''
}

verify_foundry_deployments() {
  local deployments model
  local -a models
  deployments="$(az cognitiveservices account deployment list \
    --subscription "$AUTODEV_FOUNDRY_SUBSCRIPTION_ID" \
    --resource-group "$AUTODEV_FOUNDRY_RESOURCE_GROUP" \
    --name "$AUTODEV_FOUNDRY_ACCOUNT_NAME" --output json)"
  IFS=',' read -r -a models <<<"${AUTODEV_FOUNDRY_DEFAULT_MODEL},${AUTODEV_FOUNDRY_MODELS},${AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT:-}"
  for model in "${models[@]}"; do
    [[ -n "$model" ]] || continue
    if ! jq -e --arg model "$model" 'any(.[]; .name == $model and .properties.provisioningState == "Succeeded")' <<<"$deployments" >/dev/null; then
      echo "Foundry deployment '$model' is missing or not Succeeded in the configured account." >&2
      return 1
    fi
  done
}

verify_vm_size() {
  local skus
  if [[ ! "$AUTODEV_VM_SIZE" =~ ^Standard_[A-Za-z0-9_]+$ ]]; then
    echo "AUTODEV_VM_SIZE must be a canonical Azure VM size such as Standard_D2as_v7." >&2
    return 1
  fi
  skus="$(az vm list-skus --location "$AUTODEV_AZURE_LOCATION" \
    --resource-type virtualMachines --size "$AUTODEV_VM_SIZE" --all --output json)"
  if ! jq -e --arg size "$AUTODEV_VM_SIZE" 'any(.[];
    .name == $size and
    all(.restrictions[]; .type != "Location") and
    any(.capabilities[]; .name == "CpuArchitectureType" and .value == "x64") and
    any(.capabilities[]; .name == "PremiumIO" and .value == "True") and
    any(.capabilities[]; .name == "HyperVGenerations" and (.value | contains("V2"))) and
    all(.capabilities[]; .name != "TrustedLaunchDisabled" or .value != "True")
  )' <<<"$skus" >/dev/null; then
    printf "VM size '%s' is unavailable or incompatible in %s. Export a different AUTODEV_VM_SIZE before deploying.\n" \
      "$AUTODEV_VM_SIZE" "$AUTODEV_AZURE_LOCATION" >&2
    echo "The pilot requires an unrestricted regional x64 Gen2 size with Premium disks and Trusted Launch support." >&2
    return 1
  fi
}

preserve_existing_os_disk() {
  local vm_id disk_id power_state
  export AUTODEV_EXISTING_OS_DISK_ID=''
  vm_id="$(az vm list --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --query "[?name=='${AUTODEV_AZURE_PREFIX}-vm'].id | [0]" --output tsv)"
  if [[ -z "$vm_id" ]]; then
    return 0
  fi
  disk_id="$(az vm show --ids "$vm_id" \
    --query storageProfile.osDisk.managedDisk.id --output tsv)"
  if [[ -z "$disk_id" ]]; then
    echo "The existing pilot VM has no managed OS disk ID; refusing to replace or recreate its disk." >&2
    return 1
  fi
  power_state="$(az vm get-instance-view --ids "$vm_id" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" --output tsv)"
  if [[ "$power_state" != PowerState/running ]]; then
    printf "The existing pilot VM must be running before bootstrap; current state: %s.\n" \
      "${power_state:-unknown}" >&2
    printf "Start it with: az vm start --resource-group '%s' --name '%s-vm'\n" \
      "$AUTODEV_AZURE_RESOURCE_GROUP" "$AUTODEV_AZURE_PREFIX" >&2
    return 1
  fi
  export AUTODEV_EXISTING_OS_DISK_ID="$disk_id"
  printf 'Reusing existing OS disk %s without changing its storage tier or size.\n' "$disk_id"
}

prepare_foundation() {
  local environment_id workload_profiles
  az bicep version >/dev/null
  for provider in Microsoft.App Microsoft.Compute Microsoft.ContainerRegistry \
    Microsoft.KeyVault Microsoft.Network Microsoft.Storage Microsoft.ManagedIdentity \
    Microsoft.OperationalInsights Microsoft.Insights; do
    az provider register --namespace "$provider" --wait --output none
  done
  az group create --name "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --location "$AUTODEV_AZURE_LOCATION" --output none
  environment_id="$(az resource list --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --resource-type Microsoft.App/managedEnvironments \
    --query "[?name=='${AUTODEV_AZURE_PREFIX}-sessions-env'].id | [0]" --output tsv)"
  if [[ -n "$environment_id" ]]; then
    workload_profiles="$(az resource show --ids "$environment_id" --api-version 2024-03-01 \
      --query properties.workloadProfiles --output json)"
    if ! jq -e 'type == "array" and any(.[];
      .name == "Consumption" and .workloadProfileType == "Consumption"
    )' <<<"$workload_profiles" >/dev/null; then
      printf "Environment '%s-sessions-env' has no Consumption workload profile. Sessions require a Workload profiles environment.\n" \
        "$AUTODEV_AZURE_PREFIX" >&2
      echo "Check dependent workloads, then manually delete/recreate the legacy environment. No resources were deleted." >&2
      echo "See docs/azure-pilot.md#repair-a-consumption-only-session-environment." >&2
      return 1
    fi
  fi
  az deployment group create --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-foundation" \
    --parameters infra/azure/pilot-foundation.bicepparam --output none
  export AUTODEV_PUBLIC_IP_NAME
  AUTODEV_PUBLIC_IP_NAME="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" publicIpName)"
  azure_hostname="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" publicHostname)"
}

if [[ "${1:-}" == "--prepare" ]]; then
  prepare_foundation
  printf '\nAzure hostname: %s\n' "$azure_hostname"
  printf 'Entra Web redirect URI: https://%s/api/auth/callback\n' "${AUTODEV_CUSTOM_DOMAIN:-$azure_hostname}"
  printf 'Next: provision dedicated models with --provision-foundry and configure Entra. See docs/azure-pilot.md.\n'
  exit 0
fi

if [[ "$AUTODEV_FOUNDRY_MODE" != new && "$AUTODEV_FOUNDRY_MODE" != existing ]]; then
  echo "AUTODEV_FOUNDRY_MODE must be new or existing." >&2
  exit 1
fi
if [[ "${1:-}" == "--provision-foundry" ]]; then
  if [[ "$AUTODEV_FOUNDRY_MODE" != new ]]; then
    echo "--provision-foundry requires AUTODEV_FOUNDRY_MODE=new; it never updates an existing external account." >&2
    exit 1
  fi
  provision_foundry
  verify_foundry_deployments
  printf '\nDedicated pilot Foundry account: %s\n' "$AUTODEV_FOUNDRY_ACCOUNT_NAME"
  printf 'Responses deployments: %s\n' "$AUTODEV_FOUNDRY_MODELS"
  printf 'Public inference and API keys are disabled. Deploy the pilot private endpoint and VM before testing model calls.\n'
  printf 'Next: configure Entra and application secrets, then rerun without arguments. See docs/azure-pilot.md.\n'
  exit 0
fi

required_settings=(
  AUTODEV_OIDC_CLIENT_ID AUTODEV_OIDC_CLIENT_SECRET
  AUTODEV_POSTGRES_PASSWORD AUTODEV_CREDENTIAL_MASTER_KEY AUTODEV_ADMIN_SSH_PUBLIC_KEY
)
if [[ "$AUTODEV_FOUNDRY_MODE" == existing ]]; then
  required_settings=(
    AUTODEV_FOUNDRY_ACCOUNT_NAME AUTODEV_FOUNDRY_RESOURCE_GROUP
    AUTODEV_FOUNDRY_RESPONSES_ENDPOINT AUTODEV_FOUNDRY_DEFAULT_MODEL
    "${required_settings[@]}"
  )
fi
for name in "${required_settings[@]}"; do
  if [[ -z "$(printenv "$name")" ]]; then
    echo "Export $name before deploying. See docs/azure-pilot.md." >&2
    exit 1
  fi
done

verify_vm_size

if [[ "$AUTODEV_FOUNDRY_MODE" == new ]]; then
  provision_foundry
fi

if [[ "$AUTODEV_FOUNDRY_RESPONSES_ENDPOINT" != https://*.services.ai.azure.com/*/responses ]]; then
  echo "Use the full Foundry project Responses URL ending in /openai/v1/responses." >&2
  exit 1
fi
jq -e 'type == "object"' <<<"$AUTODEV_MODEL_PRICING_JSON" >/dev/null
for name in AUTODEV_OIDC_CLIENT_SECRET \
  AUTODEV_POSTGRES_PASSWORD AUTODEV_CREDENTIAL_MASTER_KEY AUTODEV_MODEL_PRICING_JSON \
  AUTODEV_FOUNDRY_RESPONSES_ENDPOINT AUTODEV_FOUNDRY_DEFAULT_MODEL AUTODEV_FOUNDRY_MODELS \
  AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT AUTODEV_FOUNDRY_REASONING_SUMMARY; do
  value="$(printenv "$name")"
  if [[ "$value" == *$'\n'* || "$value" == *"'"* ]]; then
    echo "$name must contain neither newlines nor single quotes." >&2
    exit 1
  fi
done

export AUTODEV_FOUNDRY_SUBSCRIPTION_ID AUTODEV_TENANT_ID AUTODEV_FOUNDRY_ROLE_ID AUTODEV_SESSION_EXECUTOR_ROLE_ID
AUTODEV_FOUNDRY_SUBSCRIPTION_ID="${AUTODEV_FOUNDRY_SUBSCRIPTION_ID:-$(az account show --query id -o tsv)}"
AUTODEV_TENANT_ID="${AUTODEV_TENANT_ID:-$(az account show --query tenantId -o tsv)}"
AUTODEV_FOUNDRY_ROLE_ID="${AUTODEV_FOUNDRY_ROLE_ID:-$(az role definition list --name 'Cognitive Services User' --query '[0].name' -o tsv)}"
AUTODEV_SESSION_EXECUTOR_ROLE_ID="$(az role definition list --name 'Azure ContainerApps Session Executor' --query '[0].name' -o tsv)"
for name in AUTODEV_FOUNDRY_ROLE_ID AUTODEV_SESSION_EXECUTOR_ROLE_ID AUTODEV_OIDC_CLIENT_ID AUTODEV_TENANT_ID; do
  value="$(printenv "$name")"
  if [[ ! "$value" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ||
        "$value" == 00000000-0000-0000-0000-000000000000 ]]; then
    echo "$name must be a role or application GUID, not an empty or placeholder value." >&2
    exit 1
  fi
done

verify_foundry_deployments

prepare_foundation
preserve_existing_os_disk
export AUTODEV_REGISTRY_NAME
AUTODEV_REGISTRY_NAME="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" registryName)"
registry_server="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" registryServer)"
pull_identity="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" sessionPullIdentityResourceId)"
session_environment="$(deployment_output "${AUTODEV_AZURE_PREFIX}-foundation" containerAppsEnvironmentId)"
image_tag="${AUTODEV_IMAGE_TAG:-pilot-$(date -u +%Y%m%dT%H%M%SZ)}"

az acr build --registry "$AUTODEV_REGISTRY_NAME" --image "autodev-api:$image_tag" \
  --file apps/api/Dockerfile \
  --build-arg PIP_INDEX_URL=https://pypi.org/simple/ \
  --build-arg NPM_CONFIG_REGISTRY=https://registry.npmjs.org/ .
az acr build --registry "$AUTODEV_REGISTRY_NAME" --image "autodev-web:$image_tag" \
  --file apps/web/Dockerfile \
  --build-arg NPM_CONFIG_REGISTRY=https://registry.npmjs.org/ \
  --build-arg NEXT_PUBLIC_API_URL= \
  --build-arg WORKBENCH_API_URL=http://api:8000 .
az acr build --registry "$AUTODEV_REGISTRY_NAME" --image "autodev-session:$image_tag" \
  --file docker/azure-session/Dockerfile .

image_reference() {
  local digest
  digest="$(az acr manifest show-metadata --registry "$AUTODEV_REGISTRY_NAME" \
    --name "$1:$image_tag" --query digest --output tsv)"
  if [[ ! "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]; then
    echo "ACR did not return an immutable digest for $1." >&2
    return 1
  fi
  printf '%s/%s@%s' "$registry_server" "$1" "$digest"
}
export AUTODEV_API_IMAGE AUTODEV_WEB_IMAGE
AUTODEV_API_IMAGE="$(image_reference autodev-api)"
AUTODEV_WEB_IMAGE="$(image_reference autodev-web)"
session_image="$(image_reference autodev-session)"

export AUTODEV_SESSION_POOL_NAME="${AUTODEV_AZURE_PREFIX}-sessions"
export AUTODEV_NO_EGRESS_SESSION_POOL_NAME="${AUTODEV_AZURE_PREFIX}-offline"
for mode in EgressEnabled EgressDisabled; do
  pool="$AUTODEV_SESSION_POOL_NAME"
  [[ "$mode" != EgressDisabled ]] || pool="$AUTODEV_NO_EGRESS_SESSION_POOL_NAME"
  az deployment group create --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "$pool" --template-file infra/azure/main.bicep \
    --parameters sessionPoolName="$pool" location="$AUTODEV_AZURE_LOCATION" \
      containerAppsEnvironmentId="$session_environment" sessionImage="$session_image" \
      registryServer="$registry_server" registryIdentityResourceId="$pull_identity" \
      networkStatus="$mode" readySessionInstances=1 maxConcurrentSessions=2 \
      cpuCores=1 memory=2Gi \
      cooldownPeriodInSeconds=300 tags='{"workload":"autodev","environment":"pilot"}' \
    --output none
done
export AUTODEV_SESSION_POOL_ENDPOINT AUTODEV_NO_EGRESS_SESSION_POOL_ENDPOINT
AUTODEV_SESSION_POOL_ENDPOINT="$(deployment_output "$AUTODEV_SESSION_POOL_NAME" sessionPoolEndpoint)"
AUTODEV_NO_EGRESS_SESSION_POOL_ENDPOINT="$(deployment_output "$AUTODEV_NO_EGRESS_SESSION_POOL_NAME" sessionPoolEndpoint)"

az deployment group what-if --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --parameters infra/azure/pilot.bicepparam
az deployment group create --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --name "${AUTODEV_AZURE_PREFIX}-runtime" \
  --parameters infra/azure/pilot.bicepparam --output none

application_url="$(deployment_output "${AUTODEV_AZURE_PREFIX}-runtime" applicationUrl)"
https_ready=false
for attempt in $(seq 1 30); do
  if curl --fail --silent --show-error --connect-timeout 10 --max-time 20 \
    --output /dev/null "${application_url}/health"; then
    https_ready=true
    break
  fi
  echo "HTTPS check ${attempt}/30 failed; waiting 10s for DNS and certificate issuance." >&2
  sleep 10
done
if [[ "$https_ready" != true ]]; then
  echo "Public HTTPS verification failed. Check DNS, NSG TCP 443, and Caddy logs before inviting users." >&2
  exit 1
fi
printf '\nPilot infrastructure, bootstrap, and public HTTPS check completed: %s\n' "$application_url"
printf 'Verify model calls and sign-in using docs/azure-pilot.md before inviting users.\n'
