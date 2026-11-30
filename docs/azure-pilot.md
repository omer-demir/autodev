---
title: Azure HTTPS pilot
description: Deploy AutoDev on an Azure VM with Azure DNS, HTTPS-only ingress, Entra sign-in, and multiple Foundry models.
---

## Architecture and scope

The pilot runs Next.js, FastAPI, one durable worker, PostgreSQL, Redis, and Caddy
on one Azure VM. A Standard static Azure public IP and its Azure DNS hostname
provide HTTPS access without Cloudflare. Entra ID provides authentication and RBAC.
Use this profile for a small, trusted pilot, not production multi-tenancy.

* Only TCP port 443 is public. The NSG denies all other inbound traffic,
  including HTTP and SSH. Only the Caddy gateway publishes a host port.
* Caddy obtains and renews publicly trusted ACME certificates through the
  TLS-ALPN-01 challenge on port 443. Certificate state persists on the VM disk.
* The public IP provides explicit outbound connectivity. No NAT Gateway is
  deployed. The public IP itself has an Azure charge.
* Blob Storage, Key Vault, and the dedicated pilot Foundry account have private
  endpoints and private DNS. The new Foundry account disables public inference
  and API keys from creation. An explicitly selected existing account keeps its
  current public-network policy.
* The VM managed identity pulls images and accesses models, storage, secrets,
  and dynamic sessions. No Azure user credentials or model API keys are deployed.
* Separate Container Apps dynamic session pools enforce online and offline
  agent profiles. Each maintains one ready instance and a maximum concurrency
  of two. Each session has one CPU and 2Gi of memory. Both pools use a 300-second
  idle cooldown, the Azure service minimum.
  Neither API nor worker receives the Docker socket.
* The session environment uses the Workload profiles type with the built-in
  Consumption profile. This is not a legacy Consumption-only environment and
  does not provision dedicated workload-profile nodes.
* Basic ACR uses authenticated public endpoints for outbound image pulls.
  Private Link for ACR requires Premium.
* The gateway forwards SSE chat responses immediately and supports WebSockets.
  Browser requests remain same-origin.
* Chat history, media attachments, usage, and pricing estimates use the existing
  PostgreSQL schema. Startup initializes/migrates the database.
* API and worker share persistent workspace and AgentMesh signing-key folders.

There is no outer Cloudflare Access gate or application firewall in this profile.
The login page, web assets, and health endpoint are public; protected application
operations require Entra authentication and the appropriate application role.
Require Entra user assignment and restrict pilot membership before inviting users.
Use `https://`, not `http://`: port 80 is intentionally closed.

The deployment provisions a new Foundry account and project for the pilot.
Four OpenAI models use Responses for chat and repository agents. Anthropic
models are not provisioned or configured by the pilot automation. Application
support remains available for a later manual setup. Image generation requires
a separately deployed image model and is not included in this configuration.

> [!IMPORTANT]
> The new default resource prefix is `autodev-pilot`. This creates a separate
> deployment; it does not rename or migrate existing Azure resources or data.
> Keep an existing database password and credential master key stable when
> updating a pilot.

## 1. Prepare the deployment shell

Run the commands from the repository root in Bash on Linux, macOS, WSL, or the
devcontainer. Install Azure CLI, `jq`, `curl`, OpenSSL, and OpenSSH first. Local Docker is not
required because Azure Container Registry builds the images.

```bash
az login
az account set --subscription '<deployment-subscription-id>'
az bicep install
az version
az bicep version

export AUTODEV_AZURE_LOCATION='eastus2'
export AUTODEV_AZURE_PREFIX='autodev-pilot'
export AUTODEV_AZURE_RESOURCE_GROUP='autodev-pilot'
export AUTODEV_VM_SIZE='Standard_D2as_v7'
# Start with the Azure-provided hostname, not a stale tunnel/custom hostname.
unset AUTODEV_CUSTOM_DOMAIN AUTODEV_CLOUDFLARE_TUNNEL_TOKEN
```

Choose a region supporting your VM size and custom Container Apps dynamic
sessions. The dedicated Foundry account is created in the pilot resource group
and deployment subscription. Its region can differ through
`AUTODEV_FOUNDRY_LOCATION`. An explicitly selected existing account can be in a
different resource group or subscription, but must be in the same Entra tenant.

Your deploying identity needs resource creation permissions plus permission to
create role assignments on the pilot resources and selected Foundry account.
For example, use Contributor plus Role Based Access Control Administrator at
the required scopes. The VM itself receives narrower data-plane roles.

### VM size and regional capacity

The pilot defaults to `Standard_D2as_v7`, an x64 VM with two vCPUs and 8 GiB
of RAM. It is not a burstable B-series VM and can cost more than the earlier
`Standard_B2as_v2` default. Review the current Linux VM price for your region.
Disks, the public IP, and other services are billed separately.

Override `AUTODEV_VM_SIZE` to choose another size without editing templates:

```bash
export AUTODEV_VM_SIZE='Standard_D2as_v7'
az vm list-skus \
  --location "$AUTODEV_AZURE_LOCATION" --resource-type virtualMachines \
  --size "$AUTODEV_VM_SIZE" --all \
  --query "[?name=='${AUTODEV_VM_SIZE}'].{name:name,restrictions:restrictions}" \
  --output json
```

Full deployment checks the exact selected SKU before provisioning Foundry or
building images. It rejects location restrictions, non-x64 sizes, sizes without
Gen2 or Premium disk support, and sizes explicitly marked as not supporting
Trusted Launch. The VM uses regional placement, not an explicit availability
zone. Preparation and Foundry-only provisioning do not require VM availability.

The catalog check does not reserve capacity or guarantee allocation. Also check
regional and VM-family vCPU quota. Azure can still return `SkuNotAvailable`
during provider validation or allocation if capacity changes. Choose another
compatible size explicitly; the script never selects a potentially more
expensive fallback automatically. Keep the region unchanged when retaining the
existing public IP, hostname, and pilot resource group. Resizing an existing
VM can interrupt active chats and tasks, so schedule a maintenance window.

### Reserve the public hostname

Deploy the build/session foundation:

```bash
bash scripts/deploy-azure-pilot.sh --prepare

export AUTODEV_PUBLIC_HOSTNAME="$(
  az deployment group show \
    --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-foundation" \
    --query properties.outputs.publicHostname.value --output tsv
)"
printf 'Application URL: https://%s\n' "$AUTODEV_PUBLIC_HOSTNAME"
printf 'Entra Web redirect URI: https://%s/api/auth/callback\n' "$AUTODEV_PUBLIC_HOSTNAME"
```

The preparation command needs no Foundry settings or application secrets and
does not build images or create the VM. It creates billable foundation resources:
the public IP, ACR, Log Analytics, and the session environment. Reuse the same
subscription, region, resource group, and prefix for the full deployment.
Use the returned hostname exactly; Azure may include a DNS reuse-scope hash.
You do not need to own a domain or create a separate Azure DNS zone.

If an older preparation created a legacy Consumption-only session environment,
follow [the environment repair steps](#repair-a-consumption-only-session-environment)
before continuing. Otherwise, if preparation already returned your Azure
hostname, continue at step 2.
Preparation does not create Foundry, deploy models, configure Entra, or start
the application. Do not source your development `.env` into the deployment shell.

### Keep npm registry selection local

This development PC uses the Microsoft npm registry through its local npm
configuration and devcontainer environment. Keep that setting local; do not
commit registry URLs or credentials to the project npm configuration.
The deployment Dockerfiles default to public npm, and the Azure build commands
also pass that registry explicitly. npm configuration files are excluded from
the Docker build context.

The project `.npmrc` only sets `omit-lockfile-registry-resolved=true`.
Lockfiles retain exact versions and integrity hashes without pinning Microsoft
feed download URLs. Each environment resolves those versions through its own
configured registry.

Run dependency changes from the repository root so the workspace lockfile used
by Docker stays synchronized. The standalone web lockfile is also tracked;
refresh it after changing web dependencies:

```bash
npm install --workspace apps/web '<package-name>'
npm install --prefix apps/web --workspaces=false --package-lock-only \
  --omit-lockfile-registry-resolved --ignore-scripts --no-audit --no-fund
npm ci --include=dev
```

An `npm ci` error reporting missing packages in the lockfile is a manifest/lock
mismatch, not a registry outage. Repair the root lockfile locally, then retry
deployment:

```bash
npm install --package-lock-only --ignore-scripts --no-audit --no-fund
npm ci --dry-run --ignore-scripts --no-audit --no-fund
bash scripts/deploy-azure-pilot.sh
```

## 2. Provision dedicated Foundry models

The default `new` mode creates an isolated account named
`<prefix>-ai-<unique-suffix>` and project `<prefix>-project`. It never imports
endpoints, account names, or credentials from the development `.env`.
Existing exported account/endpoint settings are replaced by the new deployment
outputs. Your development Foundry account is not modified.

The checked-in [model configuration](../infra/azure/pilot/foundry-models.json)
contains the four OpenAI model selections from the development configuration.
These versions and the `GlobalStandard` SKU were verified against the
subscription's `eastus2` catalog:

| Deployment   | Protocol         | Version    | Capacity |
|--------------|------------------|------------|----------|
| gpt-6-luna   | OpenAI Responses | 2026-09-22 | 10       |
| gpt-6-sol    | OpenAI Responses | 2026-09-22 | 10       |
| gpt-5.4      | OpenAI Responses | 2026-03-05 | 10       |
| gpt-5.4-mini | OpenAI Responses | 2026-03-17 | 10       |

`gpt-6-luna` is the default. Capacity 10
matches the catalog default for each model and fits the quota checked for this
pilot subscription; capacity units and throughput depend on the model.
`GlobalStandard` is usage-billed, not reserved provisioned throughput, and can
process requests globally. Capacity is a rate allocation, not a spending limit.
Review your contracted model prices before inviting users.

Edit the model configuration if you need different models or throughput.
Versions are pinned with automatic upgrades disabled. The script rechecks the
requested model/version/SKU combinations in the live regional catalog before
provisioning. Azure still enforces quota, subscription eligibility, and
available deployment capacity at creation time.

### Deploy the Responses models

No Anthropic Marketplace consent, organization, country, or industry settings
are required.

```bash
export AUTODEV_FOUNDRY_MODE='new'
export AUTODEV_FOUNDRY_LOCATION='eastus2'

bash scripts/deploy-azure-pilot.sh --provision-foundry
```

This command runs Foundry What-If, creates the account/project, deploys four models
serially, and checks that every configured deployment is `Succeeded`. It does
not build images, create the VM, or require Entra application secrets.
The account starts private and keyless; model inference is unavailable from a
public laptop until you have a private access path. Test from the VM after the
full deployment creates the private endpoint and identity roles.

Inspect the account and deployed models without exporting endpoints manually:

```bash
PILOT_FOUNDRY_ACCOUNT="$(
  az deployment group show \
    --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-foundry" \
    --query properties.outputs.accountName.value --output tsv
)"
az cognitiveservices account deployment list \
  --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --name "$PILOT_FOUNDRY_ACCOUNT" \
  --query '[].{deployment:name,model:properties.model.name,version:properties.model.version,state:properties.provisioningState}' \
  --output table
```

On quota errors, inspect regional usage with
`az cognitiveservices usage list --location "$AUTODEV_FOUNDRY_LOCATION" --output table`.
Reduce the relevant manifest capacity or request quota; do not silently substitute
another model. The script never falls back to your old account.

The pilot runtime parameter file leaves the optional Anthropic endpoint and
model list at their empty template defaults, even if old shell variables remain
exported. To add Anthropic later, deploy and configure it manually, including an
explicit update to those runtime parameters. The application and runtime
template retain that support; it is not part of this automation.
Incremental deployments do not delete models previously created outside the
current manifest.

### Optional existing-account mode

Skip this subsection for the dedicated pilot. It preserves the previous workflow
only when you explicitly select `existing`. Use deployed names, not catalog IDs.

```bash
export AUTODEV_FOUNDRY_MODE='existing'
export AUTODEV_FOUNDRY_SUBSCRIPTION_ID='<foundry-subscription-id>'
export AUTODEV_FOUNDRY_RESOURCE_GROUP='<existing-foundry-resource-group>'
export AUTODEV_FOUNDRY_ACCOUNT_NAME='<existing-foundry-account>'
export AUTODEV_FOUNDRY_RESPONSES_ENDPOINT='https://<account>.services.ai.azure.com/api/projects/<project>/openai/v1/responses'
export AUTODEV_FOUNDRY_DEFAULT_MODEL='<fast-responses-deployment>'
export AUTODEV_FOUNDRY_MODELS='<fast-responses-deployment>,<strong-responses-deployment>'

# Optional existing image-generation deployment.
export AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT='<image-model-deployment>'
```

Only put OpenAI Responses deployment names in the Responses list.
Existing-account mode verifies deployments, assigns VM inference access, and
adds a private endpoint; it does not deploy models.

### Optional reasoning and usage-cost configuration

These settings work with either account mode:

```bash
# Only set this if every Responses model you will use supports it.
export AUTODEV_FOUNDRY_REASONING_SUMMARY='auto'
# Use your actual deployment names and your contracted per-million-token rates.
export AUTODEV_MODEL_PRICING_JSON='{"foundry/<deployment>":{"input_per_million_usd":0.0,"output_per_million_usd":0.0}}'
```

Omit these optional exports if you do not need them. Zero pricing rates above
are placeholders, not actual Azure prices. Without configured pricing the
application reports an unavailable estimate rather than inventing a charge.
Image generation in existing-account mode depends on the selected Responses
model's tool support; configuration alone does not make every model image-capable.
Dedicated mode clears stale image-deployment settings because no image model is
provisioned by its initial manifest.

The deployment script defaults model invocation to the built-in Cognitive
Services User role at account scope. If your tenant approves a different
Foundry inference role, export its GUID:

```bash
export AUTODEV_FOUNDRY_ROLE_ID="$(
  az role definition list --name 'Cognitive Services User' --query '[0].name' -o tsv
)"
```

The post-deployment check makes a real request to every configured chat model
using the VM identity. It verifies DNS, private connectivity, RBAC, endpoint
protocol, and deployment names together. Those calls incur model usage charges.

## 3. Choose the hostname and configure Entra

### Use the Azure hostname

The default is `https://$AUTODEV_PUBLIC_HOSTNAME`. No custom-domain setting or
tunnel token is required. Step 1 clears any previously exported tunnel hostname.

### Optional custom hostname

Skip this subsection to use the Azure hostname. To use your own hostname,
create a DNS CNAME pointing it to `$AUTODEV_PUBLIC_HOSTNAME`. For an existing
zone hosted in Azure DNS:

```bash
export AUTODEV_CUSTOM_DOMAIN='autodev.example.com'
az network dns record-set cname set-record \
  --resource-group '<dns-zone-resource-group>' \
  --zone-name 'example.com' \
  --record-set-name 'autodev' \
  --cname "$AUTODEV_PUBLIC_HOSTNAME"
```

Wait for public DNS propagation before deploying the VM. Do not proxy this
record through another service: public TCP 443 must reach Caddy for certificate
issuance and renewal. The Entra redirect URI must use this custom hostname too.

### Register the application

In the Entra admin center:

1. Create a single-tenant app registration named **AutoDev Pilot**.
2. Add the exact Web redirect URI printed by preparation, or
   `https://<custom-hostname>/api/auth/callback` if using a custom hostname.
3. Add user app roles with values `admin`, `developer`, `reviewer`, and `viewer`.
4. On the enterprise application, require user assignment.
5. Assign yourself `admin`. Assign chat/task participants `developer`;
   `viewer` is read-only and cannot create chats.
6. In the app registration's **API permissions**, select **Add a permission**,
   **Microsoft Graph**, then **Delegated permissions**. Add the OpenID permissions
   `openid`, `profile`, and `email`. The pilot uses these for sign-in, not Graph
   directory access. If the registration added `User.Read` by default, remove it
   unless you separately need it; the pilot does not call Graph on the user's behalf.
7. Have an authorized Entra administrator review these permissions and select
   **Grant admin consent for your tenant**. Confirm that each requested sign-in
   permission shows tenant-wide consent granted.
8. Create a client secret and copy its value, not its secret ID.

Requiring user assignment also requires administrator consent, even for these
basic sign-in permissions. See Microsoft's
[user-consent guidance](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/configure-user-consent)
and [admin-consent steps](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/grant-admin-consent).
An Entra Cloud Application Administrator or Application Administrator can grant
these delegated permissions. Azure subscription Owner and the AutoDev `admin`
app role do not grant that directory authority.

If sign-in displays **Need admin approval** or says only an admin can grant
permission, complete steps 6 and 7, then start a fresh sign-in from the pilot
application. Keep user assignment required and confirm the user has an assigned
app role. Do not relax tenant-wide consent policy. This Entra-only correction
needs no Azure redeployment, new client secret, or application restart.

If Microsoft sign-in succeeds but `/api/auth/callback` returns HTTP 500, inspect
the API exception separately from older Entra failures. A
`membership_user_id_fkey` violation identifies an application first-login bug,
not missing consent: identity provisioning must flush the user and organization
before inserting their membership. Use the corrected API image by rerunning the
deployment script with the same configuration and secrets. Do not delete the
database, manually insert identity rows, or grant additional Graph permissions.
A backend code correction requires an image update; consent changes alone do not.

Export the application values and read the secret without putting it into shell
history:

```bash
export AUTODEV_TENANT_ID="$(az account show --query tenantId -o tsv)"
export AUTODEV_OIDC_CLIENT_ID='<application-client-id>'
read -rsp 'Entra client secret: ' AUTODEV_OIDC_CLIENT_SECRET; echo
export AUTODEV_OIDC_CLIENT_SECRET
```

Use the tenant that owns both the app registration and the Azure resources.
Require MFA through your organization's access policies.

## 4. Generate and retain application secrets

Generate these once for a new pilot. Store them in your organization's secret
manager and reuse them on subsequent deployments. Do not commit them.

```bash
export AUTODEV_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export AUTODEV_CREDENTIAL_MASTER_KEY="$(openssl rand -hex 32)"

# Use an existing public key, or create a dedicated recovery key first.
ssh-keygen -t ed25519 -f ~/.ssh/autodev-pilot -C autodev-pilot
export AUTODEV_ADMIN_SSH_PUBLIC_KEY="$(cat ~/.ssh/autodev-pilot.pub)"
```

The SSH key is retained for private-network recovery. This deployment does not
open SSH or deploy Bastion. Use Azure Run Command for routine administration.

## 5. Deploy the pilot

```bash
bash scripts/deploy-azure-pilot.sh
```

The script performs these steps in order:

1. Validate required application settings.
2. In default `new` mode, reconcile the dedicated Foundry account/project and
   pinned models, then load its outputs. This is safe to rerun after step 2;
   it does not create a second account. In `existing` mode, verify deployments.
3. Register remaining resource providers and reconcile the foundation,
   including the existing static public IP and Azure hostname.
4. Build API, web, and session images from your current working tree in ACR,
   using public npm/PyPI registries rather than a development-only package feed.
5. Resolve image tags to immutable SHA-256 digests.
6. Deploy separate `EgressEnabled` and `EgressDisabled` dynamic session pools.
7. Run Azure What-If, then deploy the HTTPS-accessible VM, HTTPS-only NSG,
   storage, secrets, private endpoints, private DNS, and identity roles.
8. Run bootstrap through managed Run Command after those dependencies exist.
   Startup failures fail the deployment instead of reporting a ready application.
9. Verify the public HTTPS health endpoint with normal certificate validation.
   The command fails if DNS, certificate issuance, or gateway access does not work.

What-If can report `Unsupported` or `WhatIfUnidentifiableResource` for the
ACR, Foundry, and session-pool role assignments. Their resource IDs include a
GUID derived from the VM's system-assigned principal ID, which is not known
until the VM exists. These messages limit the preview; they are not deployment
failures or evidence that RBAC was skipped. The deployment still creates the
assignments before bootstrap. Review other What-If diagnostics and the actual
deployment error separately; do not suppress the entire preview.

This command creates billable Azure resources. It runs What-If for visibility,
then continues without an interactive confirmation. Review the templates before
running it. ACR builds include uncommitted code changes; review your worktree
first. Secret and local runtime directories are excluded from the build context.

Bootstrap installs Docker and Azure CLI, loads secure values from Key Vault,
starts the stack, and configures nightly compressed PostgreSQL backups to the
private `autodev-backups` Blob container. Identity propagation and initial image
pulls can take several minutes. Initial TLS certificate issuance can also take
several minutes; the deployment script retries the HTTPS check.

## 6. Verify infrastructure and every model

Check the externally reachable URL without disabling certificate validation:

```bash
APPLICATION_URL="$(
  az deployment group show \
    --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
    --name "${AUTODEV_AZURE_PREFIX}-runtime" \
    --query properties.outputs.applicationUrl.value --output tsv
)"
curl --fail "$APPLICATION_URL/health"
```

Inspect the managed bootstrap result:

```bash
SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
az rest --method get \
  --url "https://management.azure.com/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${AUTODEV_AZURE_RESOURCE_GROUP}/providers/Microsoft.Compute/virtualMachines/${AUTODEV_AZURE_PREFIX}-vm/runCommands/autodev-bootstrap?api-version=2024-07-01&\$expand=instanceView" \
  --query properties.instanceView
```

Expect a succeeded execution state and exit code `0`.

Check containers, API health, and model inference:

```bash
az vm run-command invoke \
  --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --name "${AUTODEV_AZURE_PREFIX}-vm" \
  --command-id RunShellScript \
  --scripts 'set -eu
    cd /opt/autodev
    docker compose ps
    docker compose exec -T api curl --fail http://localhost:8000/health
    docker compose exec -T api python - < /opt/autodev/check-models.py' \
  --query 'value[].message' --output tsv
```

Expect `PASS foundry/deployment` for all four configured Responses deployments.
This does not test image generation, sandbox execution, or browser access.
If model inference fails, resolve the reported HTTP/RBAC/DNS error before
inviting users. Cross-subscription private endpoints may require approval from
the Foundry owner. A successful ARM deployment alone is not proof of model access.

Complete the browser acceptance checks:

1. Open `$APPLICATION_URL` and complete Entra login.
2. Confirm unassigned identities are denied and authenticated roles are enforced.
3. Create a standalone chat with the default Responses deployment.
4. Switch to each additional Responses deployment and send a message.
5. Confirm text appears progressively, then reload to verify saved history.
6. Test an image upload, generated image, and audio transcription only with
   models supporting those features.
7. Configure a GitHub App through the application's Connectors page for repository
   access. Import a repository, then create a repository chat with the base agent.
8. Verify commands run in dynamic sessions, not on the VM. Exercise a no-network
   review agent as well to confirm offline pool routing.

The dedicated account already disables public network access and API keys.
With explicit existing-account mode, the Foundry owner can disable public
network access after confirming other workloads no longer require it.
Re-run the model check after any networking change.

## Repair a Consumption-only session environment

`EnvironmentTypeInvalid` means the session environment is the legacy
Consumption-only type. Sessions need a Workload profiles environment with the
built-in Consumption profile. The updated foundation declares that profile
explicitly and keeps the `${AUTODEV_AZURE_PREFIX}-sessions-env` name.
The deployment script stops before image builds when it detects the old type;
it never deletes or migrates environments automatically.

To keep the original name, manually delete and recreate only that environment.
Use the original deployment subscription, resource group, and prefix.

> [!WARNING]
> Do not delete an environment used by running workloads. Check the following
> list first. If it contains any apps, jobs, or session pools, stop and check
> their environment dependencies before proceeding. Environment recreation
> changes its internal addresses and requires dependent workloads to migrate.

1. Inspect workloads in the pilot resource group:

   ```bash
   az resource list \
     --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
     --query "[?type=='Microsoft.App/containerApps' || type=='Microsoft.App/jobs' || type=='Microsoft.App/sessionPools'].{name:name,type:type}" \
     --output table
   ```

2. After confirming the legacy environment has no dependent workloads, delete
   only that resource and wait for deletion to finish:

   ```bash
   session_environment_name="${AUTODEV_AZURE_PREFIX}-sessions-env"
   az resource delete \
     --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
     --resource-type Microsoft.App/managedEnvironments \
     --name "$session_environment_name" --api-version 2024-03-01
   az resource wait \
     --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
     --resource-type Microsoft.App/managedEnvironments \
     --name "$session_environment_name" --api-version 2024-03-01 \
     --deleted --interval 15 --timeout 1800
   ```

3. Recreate the foundation without rebuilding images, then inspect the profiles:

   ```bash
   bash scripts/deploy-azure-pilot.sh --prepare
   az resource show \
     --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
     --resource-type Microsoft.App/managedEnvironments \
     --name "$session_environment_name" --api-version 2024-03-01 \
     --query properties.workloadProfiles --output json
   ```

   Expect a profile with `name` and `workloadProfileType` both set to
   `Consumption`. The public IP, Azure hostname, ACR, and Foundry account stay
   unchanged. Do not delete the resource group or regenerate application secrets.

4. With the same application configuration and secrets exported, deploy:

   ```bash
   bash scripts/deploy-azure-pilot.sh
   ```

   This full run rebuilds images and provisions the session pools and runtime.

## Updates, troubleshooting, and cost controls

To publish changes, restore the same exported configuration and secrets, then
rerun `bash scripts/deploy-azure-pilot.sh`. It builds new images, pins new
digests, updates the session pools, and reapplies bootstrap. Do not change
the resource prefix when updating the same deployment.

The script discovers an existing VM's attached managed OS disk before image
builds and passes its resource ID to the runtime template. VM updates keep that
disk's storage tier and size; only a new VM requests the default 128-GiB
`Premium_LRS` disk. The script refuses to continue if disk metadata cannot be
read or if the existing VM is not running. It never starts a VM or converts a
disk automatically.

If deployment reports `osDisk.managedDisk.storageAccountType` cannot be changed
through the VM, use the updated templates and script. This occurs when the
existing disk's tier differs from the old hard-coded `Premium_LRS` request.
Do not delete the VM, recreate the disk, or change disk tier to make an
application update succeed. Direct runtime template deployments must supply
`existingOsDiskId` for an existing VM; the script discovers it automatically.

If the VM was deallocated, start it before retrying so managed Run Command can
reapply bootstrap. Starting it resumes VM compute billing:

```bash
az vm start \
  --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --name "${AUTODEV_AZURE_PREFIX}-vm"
bash scripts/deploy-azure-pilot.sh
```

If vault creation fails because `enabledForTemplateDeployment` requires
`networkAcls.bypass` to include `AzureServices`, use the updated runtime template.
The pilot does not read secrets through ARM `getSecret()` or Key Vault parameter
references, so it leaves `enabledForTemplateDeployment` disabled. Secret values
are written as vault child resources from secure deployment inputs; bootstrap
reads them using the VM managed identity through the private endpoint after
RBAC and private DNS are ready. Public access remains disabled and the firewall
bypass remains `None`. Do not enable an Azure-services bypass or delete the
vault to work around this error. Keep existing application secrets unchanged.

If a previous run failed with `InvalidSessionPoolConfiguration` for
`cooldownPeriodInSeconds`, rerun the updated script with the same exported
configuration and secrets. Azure requires a cooldown of 300 to 3600 seconds;
older script versions incorrectly passed 180. The corrected script uses 300
for both pools, and the template rejects values below that minimum.
There is no need to delete the failed pools or regenerate application secrets.
The rerun rebuilds images; selecting an existing image tag does not skip builds.
The Azure CLI `acr manifest` preview warnings are informational and do not
cause this cooldown failure.

If a run fails with `SessionPoolInvalidReadySessionInstances`, rerun the updated
script with the same configuration and secrets. This custom-container deployment
requires `0 < readySessionInstances < maxConcurrentSessions`. The script uses
one ready instance and a concurrency cap of two in each pool. Zero ready
instances are not supported for this deployment. Azure provider validation can
succeed without detecting this create-time constraint; a successful validation
alone does not confirm that a pool can be provisioned.

If a run fails with `SessionPoolContainerInvalidResourceTotal`, use the updated
script, which explicitly requests `cpuCores=1 memory=2Gi` for each pool.
Azure does not support two CPUs with 2Gi; two CPUs require 4Gi.
The runtime limits and bundled agent profiles now match the one-CPU size.
Update custom or saved agent definitions and explicit configuration overrides
that still use `python-hyperv-2cpu-2gi-*` to the matching
`python-hyperv-1cpu-2gi-egress` or `python-hyperv-1cpu-2gi-no-egress` profile.
The application rejects mismatched profiles instead of silently changing them.

If a run fails on `session-pool-logs` with
`CategoryGroup: 'allLogs' is not supported`, rerun the updated script with the
same configuration and secrets. The session pool can already be provisioned
successfully even though its diagnostic setting failed. Do not delete the pool
or environment for this error. Pool diagnostics support `AllMetrics`, not log
categories; the corrected template exports only those metrics.
Console logging remains enabled through the managed environment into the
foundation workspace `${AUTODEV_AZURE_PREFIX}-logs`, using
`AppEnvSessionConsoleLogs_CL`. The per-pool workspaces receive exported metrics.
This error is unrelated to the local npm or Python package registries.

Managed Run Command reapplies changed configuration; VM custom data is not used
as an update mechanism. Restarting the stack interrupts active chats and tasks,
so schedule a maintenance window. Do not rotate the PostgreSQL password by
changing only an environment variable: an existing data directory retains its
database role password. Rotate it in PostgreSQL and Key Vault together.

Inspect logs without opening SSH:

```bash
az vm run-command invoke \
  --resource-group "$AUTODEV_AZURE_RESOURCE_GROUP" \
  --name "${AUTODEV_AZURE_PREFIX}-vm" \
  --command-id RunShellScript \
  --scripts 'tail -n 100 /var/log/autodev-bootstrap.log
    cd /opt/autodev
    docker compose logs --tail 100 api worker gateway' \
  --query 'value[].message' --output tsv
```

* Keep one worker and one ready session per pool. Each of the two session pools
  permits two concurrent sessions, for a combined ceiling of four.
  Both pools maintain warm capacity even when no tasks are running and can incur
  idle charges. The 300-second cooldown expires allocated idle sessions; it does
  not scale the configured ready capacity to zero.
* Use Foundry quotas and Azure budgets. Budget alerts are not a spending cutoff.
* Pin PostgreSQL, Redis, and Caddy images to tested digests before
  extending the pilot. API, web, and session images are digest-pinned by the script.
* PostgreSQL backups are nightly; Blob soft deletion is 14 days. Test restores.
  Agent signing keys in `/opt/autodev/data/agentmesh` also need protected backups;
  database dumps alone are not a complete VM recovery plan.
* Local PostgreSQL, Redis, and signing keys reside on the OS disk. Do not delete
  the VM or disk without verifying recovery copies.
* Preserve `/opt/autodev/data/caddy` across restarts and updates to retain
  certificates and ACME account state. Repeatedly deleting it can trigger
  certificate-authority rate limits.
* Evaluation adapters still require a separately configured Copilot or Ollama
  runtime. The pilot does not deploy Ollama. Ordinary Foundry chat and agent
  tasks do not require those evaluators.
* Deallocate the VM when unused. This does not stop the session pools or their
  warm capacity. The static public IP, storage, registry, session pools, and
  other retained services still incur charges.

```bash
az vm deallocate -g "$AUTODEV_AZURE_RESOURCE_GROUP" -n "${AUTODEV_AZURE_PREFIX}-vm"
az vm start -g "$AUTODEV_AZURE_RESOURCE_GROUP" -n "${AUTODEV_AZURE_PREFIX}-vm"
```

### Migrating an already deployed tunnel-based pilot

Run preparation with the existing prefix and resource group, update the Entra
redirect URI, then deploy using the existing database password and master key.
To retain an already used Foundry account, explicitly set
`AUTODEV_FOUNDRY_MODE=existing`; the new default provisions a dedicated account.
Bootstrap removes the old tunnel container with Compose's `--remove-orphans`.
Do not regenerate secrets or change the resource prefix.

ARM incremental deployments do not delete resources removed from a template.
An old NAT Gateway and its outbound public IP can remain billable. After
verifying that the control-plane subnet is no longer associated with that NAT
Gateway and that direct HTTPS works, review and remove those unused resources
separately. Revoke the old tunnel token and remove its Cloudflare configuration.
The deployment script does not delete existing Azure resources automatically.

Azure now defaults newer VNet APIs to private subnets. This pilot uses its
explicitly associated public IP for outbound access rather than legacy default
outbound connectivity. See
[Azure outbound connectivity](https://learn.microsoft.com/en-us/azure/virtual-network/ip-services/default-outbound-access)
and [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)
for networking and certificate requirements.
