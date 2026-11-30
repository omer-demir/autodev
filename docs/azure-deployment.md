---
title: Azure session deployment
description: Deploy Azure Container Apps dynamic sessions and choose a control-plane hosting profile.
---

For the pilot chatbot deployment with multiple Foundry models, an Azure VM,
Azure-provided DNS, and HTTPS-only ingress, follow the
[Azure HTTPS pilot runbook](azure-pilot.md).

The Azure sandbox uses a custom Azure Container Apps dynamic session pool. Each session runs in a Hyper-V boundary. Deploy separate pools for the `none` and `bridge` agent network profiles; a pool's egress mode is immutable for an active workload and the API fails closed on a profile mismatch.

The production control plane runs the API and worker as separate Container Apps. PostgreSQL owns durable application and execution state, Redis carries replayable events, Blob Storage owns workspace revisions and evidence, and Key Vault stores tenant connector credentials. API replicas do not execute queued tasks.

## Build the image

```bash
az acr build \
  --registry <registry-name> \
  --image autodev-session:1.0.0 \
  --file docker/azure-session/Dockerfile .
```

Pin `sessionImage` to an immutable digest for production. Grant the user-assigned identity passed as `registryIdentityResourceId` the `AcrPull` role on the registry.

## Deploy the pool

Create a Workload profiles Container Apps environment with the built-in
Consumption profile, then update `infra/azure/main.bicepparam`. Legacy
Consumption-only environments do not support these session pools. The
[pilot foundation](../infra/azure/pilot-foundation.bicep) declares the required
profile. For an existing legacy environment, follow the
[environment repair steps](azure-pilot.md#repair-a-consumption-only-session-environment).
Then run:

```bash
az deployment group create \
  --resource-group <resource-group> \
  --template-file infra/azure/main.bicep \
  --parameters infra/azure/main.bicepparam
```

Grant the API workload identity the Azure ContainerApps Session Executor role scoped to the emitted `sessionPoolId`. Configure the API with:

```text
WORKBENCH_SANDBOX_PROVIDER=azure
WORKBENCH_AZURE_SESSION_POOL_ENDPOINT=<sessionPoolEndpoint>
WORKBENCH_AZURE_SESSION_POOL_NETWORK_MODE=none
WORKBENCH_AZURE_SESSION_POOL_PROFILE=python-hyperv-1cpu-2gi-no-egress
WORKBENCH_AZURE_SESSION_POOL_CPU_LIMIT=1
WORKBENCH_AZURE_SESSION_POOL_MEMORY_MB=2048
```

The API authenticates with `DefaultAzureCredential`. Do not put Azure credentials in agent definitions or session environment variables.

Timed sessions require `cooldownPeriodInSeconds` between 300 and 3600.
The template enforces that range and defaults to 300 seconds; shorter values
fail Azure validation. Custom-container dynamic pools require
`0 < readySessionInstances < maxConcurrentSessions`; the template requires at
least one ready instance and a concurrency limit of at least two. When changing
these parameters, keep the ready count strictly below the concurrency limit.
The pilot uses one ready instance, a concurrency cap of two, and a 300-second
cooldown in each of the online and offline pools. Both pools maintain warm
capacity and can incur idle charges even when the VM is deallocated.

The pilot uses one CPU and 2Gi of memory per session. The shared template supports
one or two whole CPUs and defaults memory to 2Gi per CPU: `cpuCores=1` uses
`memory=2Gi`, while `cpuCores=2` uses `memory=4Gi`. If you override memory
explicitly, keep that pairing. Two CPUs with 2Gi is not supported.
Keep the application limits and agent pool profiles aligned with the deployed
size. The bundled agents use `python-hyperv-1cpu-2gi-egress` or
`python-hyperv-1cpu-2gi-no-egress`.

## Deploy the control plane

Build and push the API image, then pin it by digest:

```bash
az acr build \
  --registry <registry-name> \
  --image autodev-api:<version> \
  --file apps/api/Dockerfile .
```

Create an ACR pull identity and grant it `AcrPull`. Set the session executor role definition GUID from your tenant's Azure ContainerApps Session Executor role:

```bash
az role definition list \
  --name "Azure ContainerApps Session Executor" \
  --query '[0].name' -o tsv
```

Update `infra/azure/control-plane.bicepparam`. Supply secrets through environment variables so they do not enter parameter files or deployment history:

```bash
export AUTODEV_POSTGRES_ADMIN_PASSWORD='<generated-password>'
export AUTODEV_GITHUB_OAUTH_CLIENT_ID='<client-id>'
export AUTODEV_GITHUB_OAUTH_CLIENT_SECRET='<client-secret>'

az deployment group create \
  --resource-group <resource-group> \
  --template-file infra/azure/control-plane.bicep \
  --parameters infra/azure/control-plane.bicepparam
```

The control-plane template provisions:

- A zone-redundant Container Apps environment with an externally routed API and independently scaled worker.
- PostgreSQL Flexible Server with TLS, backups, and zone-redundant high availability.
- TLS-only Azure Cache for Redis for event streams.
- ZRS Blob Storage with soft deletion for workspace revisions and evidence.
- RBAC-enabled Key Vault with purge protection for tenant connector credentials.
- A user-assigned workload identity with Blob Data Contributor, Key Vault Secrets Officer, and session executor access.
- PostgreSQL-based KEDA scaling for queued execution jobs.

The API image embeds agent, policy, skill, harness, MCP, workflow, evaluation, and prompt definitions. Publish a new immutable image when these definitions change; do not mount mutable registry folders in Azure.

The template currently enables Azure-service public endpoints for PostgreSQL, Redis, Storage, and Key Vault to keep the first deployment self-contained. Before handling production tenant data, attach the Container Apps environment to a VNet, add private endpoints and private DNS for each state service, and disable their public network access.

The worker uses the Azure session provider and must not receive a Docker socket. `AZURE_CLIENT_ID` selects the workload identity explicitly because each Container App also has an ACR pull identity.

Grant the emitted workload identity the model invocation role required by the configured Microsoft Foundry project. The Foundry project may live in another resource group or subscription, so this assignment is intentionally outside the control-plane template.

## Operations

The session-pool template uses the `2026-07-01` stable API, whose container
schema supports the configured startup and liveness probes. Its diagnostic
setting exports `AllMetrics` to the per-pool Log Analytics workspace and alerts
when a pool configured with ready capacity reports no ready sessions for five
minutes. Session pools do not expose log categories or the `allLogs` category
group, so the pool diagnostic setting must not request them. Derived workspace
names stay within 63 characters; existing names for pool names up to 58
characters are unchanged.

Session logs belong to the Container Apps managed environment, not the pool's
diagnostic setting. The pilot foundation keeps direct `log-analytics` logging
enabled on the environment, targeting `${namePrefix}-logs`. Query that workspace
for session console output:

```kusto
AppEnvSessionConsoleLogs_CL
| where TimeGenerated > ago(1h)
| order by TimeGenerated desc
```

For an environment separately configured to use Azure Monitor diagnostic
settings instead of direct Log Analytics logging, the session log categories
are `AppEnvSessionConsoleLogs`, `AppEnvSessionLifeCycleLogs`, and
`AppEnvSessionPoolEventLogs`. Configure them at environment scope, not pool
scope. The corresponding resource-specific tables are
`AppEnvSessionConsoleLogs`, `AppEnvSessionLifecycleLogs`, and
`AppEnvSessionPoolEventLogs`.

The custom image rejects unsafe archives and credential-like environment names. The control plane imports the latest host workspace before every command, exports remote changes immediately afterward, and refuses to apply an export if the host changed concurrently.
