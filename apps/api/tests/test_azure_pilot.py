import json
import re
import runpy
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import yaml

from app.config import Settings
from app.providers.sandbox.azure_container_apps import AzureContainerAppsSessionProvider
from app.providers.sandbox.azure_pool_router import AzureSessionPoolRouter
from app.providers.sandbox.factory import get_sandbox_provider

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.asyncio
async def test_router_keeps_offline_and_online_sessions_on_their_own_pools():
    online = AsyncMock(spec=AzureContainerAppsSessionProvider)
    online.network_mode = "bridge"
    online.create.return_value = {"container_id": "online"}
    online.execute.return_value = {"output": "online"}
    offline = AsyncMock(spec=AzureContainerAppsSessionProvider)
    offline.create.return_value = {"container_id": "offline"}
    offline.execute_args.return_value = {"output": "offline"}
    router = AzureSessionPoolRouter(online, offline)
    online_project = {"network_mode": "bridge"}
    offline_project = {"network_mode": "none"}

    await router.create(online_project)
    await router.create(offline_project)
    assert await router.execute("online", "echo online") == {"output": "online"}
    assert await router.execute_args("offline", ["echo", "offline"]) == {"output": "offline"}
    await router.kill("online")
    await router.kill("offline")

    online.create.assert_awaited_once_with(online_project)
    offline.create.assert_awaited_once_with(offline_project)
    online.execute.assert_awaited_once_with("online", "echo online")
    offline.execute_args.assert_awaited_once_with(
        "offline", ["echo", "offline"], network_access=False
    )
    online.kill.assert_awaited_once_with("online")
    offline.kill.assert_awaited_once_with("offline")
    with pytest.raises(RuntimeError, match="Unknown Azure"):
        await router.execute("online", "echo stale")


@pytest.mark.asyncio
async def test_router_readiness_fails_when_either_pool_is_unavailable():
    online = AsyncMock(spec=AzureContainerAppsSessionProvider)
    offline = AsyncMock(spec=AzureContainerAppsSessionProvider)
    online.readiness.return_value = {"ready": True, "provider": "azure"}
    offline.readiness.return_value = {"ready": False, "error": "token unavailable"}

    status = await AzureSessionPoolRouter(online, offline).readiness()

    assert status["ready"] is False
    assert status["pools"][1]["error"] == "token unavailable"


def test_factory_wires_both_immutable_network_profiles():
    settings = SimpleNamespace(
        sandbox_provider="azure",
        azure_session_pool_endpoint="https://online.example",
        azure_session_pool_no_egress_endpoint="https://offline.example",
        azure_session_pool_network_mode="bridge",
        azure_session_pool_profile="python-hyperv-1cpu-2gi-egress",
        azure_session_pool_cpu_limit=1,
        azure_session_pool_memory_mb=2048,
    )
    get_sandbox_provider.cache_clear()
    try:
        with patch("app.providers.sandbox.factory.get_settings", return_value=settings):
            provider = get_sandbox_provider()
        assert isinstance(provider, AzureSessionPoolRouter)
        assert provider.primary.endpoint == settings.azure_session_pool_endpoint
        assert provider.primary.pool_profile == "python-hyperv-1cpu-2gi-egress"
        assert provider.primary.cpu_limit == provider.offline.cpu_limit == 1
        assert provider.primary.memory_mb == provider.offline.memory_mb == 2048
        assert provider.offline.endpoint == settings.azure_session_pool_no_egress_endpoint
        assert provider.offline.network_mode == "none"
        assert provider.offline.pool_profile == "python-hyperv-1cpu-2gi-no-egress"
    finally:
        get_sandbox_provider.cache_clear()


@pytest.mark.asyncio
async def test_offline_pool_still_rejects_network_access():
    provider = AzureContainerAppsSessionProvider(
        endpoint="https://offline.example",
        network_mode="none",
        pool_profile="python-hyperv-1cpu-2gi-no-egress",
        cpu_limit=1,
        memory_mb=2048,
    )
    with pytest.raises(RuntimeError, match="does not permit network"):
        await provider.execute_args("offline", ["curl", "https://example.com"], network_access=True)
    await provider._client.aclose()


def test_pilot_bootstrap_routes_streams_and_persists_agent_keys():
    bootstrap = (ROOT / "infra/azure/pilot/bootstrap.sh").read_text()
    compose = yaml.safe_load(
        bootstrap.split("cat >/opt/autodev/compose.yaml <<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    )
    assert compose["name"] == "autodev-pilot"
    for name, service in compose["services"].items():
        if name != "gateway":
            assert "ports" not in service
        assert not any("docker.sock" in mount for mount in service.get("volumes", []))
    gateway = compose["services"]["gateway"]
    assert gateway["ports"] == ["443:443/tcp"]
    assert "/opt/autodev/data/caddy:/data" in gateway["volumes"]
    assert "/opt/autodev/data/caddy-config:/config" in gateway["volumes"]
    assert "cloudflared" not in compose["services"]
    assert "CLOUDFLARE_TUNNEL_TOKEN" not in bootstrap
    assert "disable_http_challenge" in bootstrap
    assert "auto_https disable_redirects" in bootstrap
    for name in ("api", "worker"):
        assert "/opt/autodev/data/agentmesh:/data/agentmesh" in compose["services"][name]["volumes"]
    assert "flush_interval -1" in bootstrap
    for setting in (
        "FOUNDRY_ANTHROPIC_ENDPOINT",
        "FOUNDRY_ANTHROPIC_MODELS",
        "FOUNDRY_IMAGE_GENERATION_DEPLOYMENT",
        "FOUNDRY_REASONING_SUMMARY",
        "MODEL_PRICING_JSON",
        "AZURE_SESSION_POOL_NO_EGRESS_ENDPOINT",
    ):
        assert f"WORKBENCH_{setting}=" in bootstrap
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    for placeholder in set(re.findall(r"__[A-Z_]+__", bootstrap)):
        assert f"'{placeholder}'" in template, placeholder


def test_pilot_exposes_only_https_and_uses_azure_dns_without_nat():
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    security_rules = template.split("securityRules: [", 1)[1].split("\n    ]", 1)[0]
    assert re.findall(r"destinationPortRange: '([^']+)'", security_rules) == ["443", "*"]
    assert "name: 'AllowHttps'" in security_rules
    assert "name: 'DenyAllInbound'" in security_rules
    assert "publicIPAddress: {\n            id: publicIp.id" in template
    assert "Microsoft.Network/natGateways" not in template
    assert "defaultOutboundAccess: false" in template
    assert "publicIp.properties.dnsSettings.fqdn" in template
    foundation = (ROOT / "infra/azure/pilot-foundation.bicep").read_text()
    assert "domainNameLabelScope: 'ResourceGroupReuse'" in foundation
    assert "publicIPAllocationMethod: 'Static'" in foundation


def test_private_vault_does_not_enable_unused_arm_secret_retrieval():
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    vault = template.split("resource keyVault ", 1)[1].split("\nresource ", 1)[0]
    assert "enabledForTemplateDeployment: false" in vault
    assert "enableRbacAuthorization: true" in vault
    assert "publicNetworkAccess: 'Disabled'" in vault
    assert "bypass: 'None'" in vault
    assert "defaultAction: 'Deny'" in vault
    assert "getSecret(" not in template
    assert "getSecret(" not in (ROOT / "infra/azure/pilot.bicepparam").read_text()


def test_bootstrap_reads_vault_secrets_with_identity_after_private_access_is_ready():
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    bootstrap_resource = template.split("resource bootstrap ", 1)[1].split("\noutput ", 1)[0]
    for dependency in (
        "vmVaultRole", "vaultPrivateDnsGroup", "vaultPrivateDnsLink",
        "postgresPasswordSecret", "credentialMasterKeySecret", "oidcClientSecretResource",
    ):
        assert dependency in bootstrap_resource
    bootstrap = (ROOT / "infra/azure/pilot/bootstrap.sh").read_text()
    assert "az login --identity" in bootstrap
    assert "az keyvault secret show" in bootstrap
    for name in ("postgres-password", "credential-master-key", "oidc-client-secret"):
        assert f"$(get_secret {name})" in bootstrap


def test_pilot_foundation_keeps_environment_name_and_uses_consumption_workload_profile():
    foundation = (ROOT / "infra/azure/pilot-foundation.bicep").read_text()
    assert "name: '${namePrefix}-sessions-env'" in foundation
    assert "workloadProfiles: [" in foundation
    assert "name: 'Consumption'" in foundation
    assert "workloadProfileType: 'Consumption'" in foundation
    assert "output containerAppsEnvironmentId string = environment.id" in foundation


def test_session_pool_diagnostics_export_supported_metrics_without_log_categories():
    template = (ROOT / "infra/azure/main.bicep").read_text()
    diagnostics = template.split("resource diagnostics ", 1)[1].split("\nresource ", 1)[0]
    assert "scope: sessionPool" in diagnostics
    assert "workspaceId: logs.id" in diagnostics
    assert "category: 'AllMetrics'" in diagnostics
    assert "enabled: true" in diagnostics
    assert "categoryGroup:" not in diagnostics
    assert not re.search(r"(?m)^\s+logs:", diagnostics)


def test_session_console_logging_remains_configured_at_environment_scope():
    foundation = (ROOT / "infra/azure/pilot-foundation.bicep").read_text()
    assert "appLogsConfiguration: {" in foundation
    assert "destination: 'log-analytics'" in foundation
    assert "customerId: logs.properties.customerId" in foundation
    assert "sharedKey: logs.listKeys().primarySharedKey" in foundation


def test_pilot_vm_size_defaults_and_override_are_wired_to_hardware():
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    parameters = (ROOT / "infra/azure/pilot.bicepparam").read_text()
    assert "param vmSize string = 'Standard_D2as_v7'" in template
    assert "vmSize: vmSize" in template
    assert "param vmSize = readEnvironmentVariable('AUTODEV_VM_SIZE', 'Standard_D2as_v7')" in parameters


def test_pilot_preserves_existing_os_disk_and_keeps_new_vm_disk_defaults():
    template = (ROOT / "infra/azure/pilot.bicep").read_text()
    parameters = (ROOT / "infra/azure/pilot.bicepparam").read_text()
    assert "param existingOsDiskId string = ''" in template
    assert "param existingOsDiskId = readEnvironmentVariable('AUTODEV_EXISTING_OS_DISK_ID', '')" in parameters
    os_disk = template.split("osDisk: empty(existingOsDiskId) ? {", 1)[1].split("    osProfile:", 1)[0]
    new_disk, existing_disk = os_disk.split("} : {", 1)
    assert "storageAccountType: 'Premium_LRS'" in new_disk
    assert "diskSizeGB: osDiskSizeGb" in new_disk
    assert "id: existingOsDiskId" in existing_disk
    assert "storageAccountType:" not in existing_disk
    assert "diskSizeGB:" not in existing_disk


def test_obsolete_family_demo_components_are_removed():
    for directory in ("infra/azure", "scripts", "docs"):
        assert not list((ROOT / directory).glob("*family-demo*"))


@pytest.mark.parametrize(
    "parameter,minimum,default",
    [("readySessionInstances", 1, 1), ("maxConcurrentSessions", 2, 20)],
)
def test_session_pool_requires_positive_ready_capacity_below_concurrency(parameter, minimum, default):
    template = (ROOT / "infra/azure/main.bicep").read_text()
    assert re.search(
        rf"@minValue\({minimum}\)\s+param {parameter} int = {default}\b",
        template,
    )


def test_pilot_resource_size_matches_runtime_defaults():
    defaults = Settings.model_fields
    assert defaults["azure_session_pool_cpu_limit"].default == 1
    assert defaults["azure_session_pool_memory_mb"].default == 2048
    assert defaults["azure_session_pool_profile"].default == "python-hyperv-1cpu-2gi-egress"
    template = (ROOT / "infra/azure/main.bicep").read_text()
    assert "param cpuCores int = 1" in template
    assert "param memory string = cpuCores == 1 ? '2Gi' : '4Gi'" in template
    bootstrap = (ROOT / "infra/azure/pilot/bootstrap.sh").read_text()
    assert "WORKBENCH_AZURE_SESSION_POOL_CPU_LIMIT='1'" in bootstrap
    assert "WORKBENCH_AZURE_SESSION_POOL_MEMORY_MB='2048'" in bootstrap
    runtime = (ROOT / "infra/azure/pilot.bicep").read_text()
    assert "'python-hyperv-1cpu-2gi-egress'" in runtime
    assert "'python-hyperv-1cpu-2gi-no-egress'" in runtime


@pytest.mark.parametrize("agent_path", sorted((ROOT / "agents").glob("*.yaml")), ids=lambda p: p.stem)
def test_bundled_agents_match_supported_pilot_resource_profiles(agent_path):
    environment = yaml.safe_load(agent_path.read_text())["environment"]
    suffix = "no-egress" if environment["network_mode"] == "none" else "egress"
    assert environment["pool_profile"] == f"python-hyperv-1cpu-2gi-{suffix}"


def test_session_pool_enforces_azure_cooldown_and_preserves_supported_health_probes():
    template = (ROOT / "infra/azure/main.bicep").read_text()
    assert re.search(
        r"@minValue\(300\)\s+@maxValue\(3600\)\s+"
        r"param cooldownPeriodInSeconds int = 300",
        template,
    )
    assert "Microsoft.App/sessionPools@2026-07-01" in template
    assert "type: 'Startup'" in template
    assert "path: '/ready'" in template
    assert "type: 'Liveness'" in template
    assert "path: '/health'" in template
    assert "length(sessionPoolName) <= 58" in template
    assert "'${sessionPoolName}-logs'" in template
    assert "take(sessionPoolName, 44)" in template
    assert "uniqueString(resourceGroup().id, sessionPoolName)" in template
    assert "name: take(logWorkspaceName, 63)" in template


@pytest.mark.parametrize(
    "manifest_path,lock_path,package_path",
    [
        ("package.json", "package-lock.json", ""),
        ("apps/web/package.json", "package-lock.json", "apps/web"),
        ("apps/web/package.json", "apps/web/package-lock.json", ""),
    ],
)
def test_npm_locks_match_manifests_without_registry_specific_download_urls(
    manifest_path, lock_path, package_path
):
    manifest = json.loads((ROOT / manifest_path).read_text())
    lock = json.loads((ROOT / lock_path).read_text())
    locked_package = lock["packages"][package_path]
    for field in ("dependencies", "devDependencies", "optionalDependencies"):
        assert locked_package.get(field, {}) == manifest.get(field, {})
    for path, package in lock["packages"].items():
        if "node_modules/" in path and not package.get("link"):
            assert "resolved" not in package, path
            assert package.get("version"), path
            if not package.get("inBundle"):
                assert package.get("integrity"), path


def test_npm_registry_stays_local_and_container_builds_default_to_public_npm():
    config = (ROOT / ".npmrc").read_text()
    assert "omit-lockfile-registry-resolved=true" in config.splitlines()
    assert not re.search(r"(?m)^\s*(?:@[^:]+:)?registry\s*=", config)
    for path in ("apps/api/Dockerfile", "apps/web/Dockerfile"):
        dockerfile = (ROOT / path).read_text()
        assert "ARG NPM_CONFIG_REGISTRY=https://registry.npmjs.org/" in dockerfile
        assert "packagefeedproxy.microsoft.io/npm" not in dockerfile
    assert "**/.npmrc" in (ROOT / ".dockerignore").read_text().splitlines()


@pytest.mark.parametrize(
    "settings,error",
    [
        ({"AUTODEV_FOUNDRY_MODE": "existing"}, "Export AUTODEV_FOUNDRY_ACCOUNT_NAME"),
        ({}, "Export AUTODEV_OIDC_CLIENT_ID"),
        (
            {"AUTODEV_FOUNDRY_MODE": "unsupported"},
            "AUTODEV_FOUNDRY_MODE must be new or existing",
        ),
    ],
)
def test_deploy_script_fails_before_azure_calls_when_required_settings_are_missing(
    tmp_path, settings, error
):
    for name in ("az", "jq", "curl"):
        tool = tmp_path / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o750)
    result = subprocess.run(
        ["bash", "scripts/deploy-azure-pilot.sh"],
        cwd=ROOT,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", **settings},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert error in result.stderr


def test_dedicated_foundry_manifest_only_provisions_openai_models():
    manifest = json.loads((ROOT / "infra/azure/pilot/foundry-models.json").read_text())
    assert manifest["defaultModel"] == "gpt-6-luna"
    assert {
        spec["name"]: (spec["format"], spec["version"]) for spec in manifest["deployments"]
    } == {
        "gpt-6-luna": ("OpenAI", "2026-09-22"),
        "gpt-6-sol": ("OpenAI", "2026-09-22"),
        "gpt-5.4": ("OpenAI", "2026-03-05"),
        "gpt-5.4-mini": ("OpenAI", "2026-03-17"),
    }
    assert all(
        spec["sku"] == "GlobalStandard" and spec["capacity"] == 10
        for spec in manifest["deployments"]
    )
    template = (ROOT / "infra/azure/pilot-foundry.bicep").read_text()
    assert "publicNetworkAccess: 'Disabled'" in template
    assert "disableLocalAuth: true" in template
    assert "allowProjectManagement: true" in template
    assert "format: 'OpenAI'" in template
    assert "modelProviderData" not in template
    assert "@batchSize(1)" in template
    assert "versionUpgradeOption: 'NoAutoUpgrade'" in template


def test_pilot_automation_has_no_anthropic_configuration_or_consent():
    for path in (
        "infra/azure/pilot-foundry.bicep",
        "infra/azure/pilot-foundry.bicepparam",
        "scripts/deploy-azure-pilot.sh",
    ):
        source = (ROOT / path).read_text().lower()
        assert "anthropic" not in source
        assert "claude" not in source
        assert "marketplace" not in source
    parameters = (ROOT / "infra/azure/pilot.bicepparam").read_text()
    assert "foundryAnthropic" not in parameters
    assert "AUTODEV_FOUNDRY_ANTHROPIC" not in parameters


@pytest.mark.parametrize(
    "custom_domain,mode",
    [
        ("", "deploy"),
        ("pilot.example.com", "deploy"),
        ("", "prepare"),
        ("", "tls-failure"),
        ("", "new-foundry"),
        ("", "provision-foundry"),
        ("", "model-unavailable"),
        ("", "model-version-unavailable"),
        ("", "model-sku-unavailable"),
        ("", "catalog-error"),
        ("", "model-failure"),
        ("", "missing-foundry-output"),
        ("", "workload-profile-environment"),
        ("", "legacy-environment"),
        ("", "environment-list-error"),
        ("", "environment-show-error"),
        ("", "vm-size-override"),
        ("", "vm-zone-restricted"),
        ("", "vm-location-restricted"),
        ("", "vm-missing"),
        ("", "vm-sku-query-error"),
        ("", "vm-arm64"),
        ("", "vm-no-premium"),
        ("", "vm-no-gen2"),
        ("", "vm-no-trustedlaunch"),
        ("", "vm-invalid-size"),
        ("", "existing-vm"),
        ("", "existing-vm-deallocated"),
        ("", "existing-vm-list-error"),
        ("", "existing-vm-show-error"),
        ("", "existing-vm-no-managed-disk"),
        ("", "existing-vm-state-error"),
        ("", "existing-vm-state-missing"),
        ("", "new-vm-stale-disk"),
    ],
)
def test_deploy_script_orchestrates_both_pools_and_digest_pinned_images(
    tmp_path, custom_domain, mode
):
    jq = shutil.which("jq")
    if jq is None:
        pytest.skip("jq is required for the deployment script integration test")
    (tmp_path / "jq").symlink_to(jq)
    az = tmp_path / "az"
    az.write_text("""#!/usr/bin/env python3
import json
import os
import sys
args = sys.argv[1:]
mode = os.environ["PILOT_DEPLOYMENT_MODE"]
new_foundry = mode not in {"deploy", "prepare", "tls-failure"}
with open(os.environ["PILOT_MODEL_MANIFEST"]) as source:
    specs = json.load(source)["deployments"]
with open(os.environ["PILOT_AZ_CALLS"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["vm", "list-skus"]:
    assert args[args.index("--size") + 1] == os.environ["AUTODEV_VM_SIZE"]
    if mode == "vm-sku-query-error":
        print("VM SKU catalog access denied", file=sys.stderr)
        sys.exit(3)
    caps = {
        "CpuArchitectureType": "Arm64" if mode == "vm-arm64" else "x64",
        "PremiumIO": "False" if mode == "vm-no-premium" else "True",
        "HyperVGenerations": "V1" if mode == "vm-no-gen2" else "V1,V2",
    }
    if mode == "vm-no-trustedlaunch":
        caps["TrustedLaunchDisabled"] = "True"
    restrictions = []
    if mode in {"vm-zone-restricted", "vm-location-restricted"}:
        restrictions = [{
            "type": "Zone" if mode == "vm-zone-restricted" else "Location",
            "reasonCode": "NotAvailableForSubscription",
        }]
    print(json.dumps([] if mode == "vm-missing" else [{
        "name": os.environ["AUTODEV_VM_SIZE"],
        "restrictions": restrictions,
        "capabilities": [{"name": name, "value": value} for name, value in caps.items()],
    }]))
elif args[:2] == ["vm", "list"]:
    if mode == "existing-vm-list-error":
        print("VM list access denied", file=sys.stderr)
        sys.exit(3)
    if mode.startswith("existing-vm"):
        print("/subscriptions/test/resourceGroups/autodev-pilot/providers/Microsoft.Compute/virtualMachines/autodev-pilot-vm")
elif args[:2] == ["vm", "show"]:
    if mode == "existing-vm-show-error":
        print("VM details access denied", file=sys.stderr)
        sys.exit(3)
    if mode != "existing-vm-no-managed-disk":
        print("/subscriptions/test/resourceGroups/autodev-pilot/providers/Microsoft.Compute/disks/existing-standard-os-disk")
elif args[:2] == ["vm", "get-instance-view"]:
    if mode == "existing-vm-state-error":
        print("VM instance view access denied", file=sys.stderr)
        sys.exit(3)
    if mode != "existing-vm-state-missing":
        print("PowerState/deallocated" if mode == "existing-vm-deallocated" else "PowerState/running")
elif args[:3] == ["cognitiveservices", "model", "list"]:
    if mode == "catalog-error":
        print("Model catalog access denied", file=sys.stderr)
        sys.exit(3)
    print(json.dumps([
        {"kind": "AIServices", "model": {
            "format": spec["format"], "name": spec["model"],
            "version": "unavailable" if mode == "model-version-unavailable" else spec["version"],
            "skus": [{"name": "unavailable" if mode == "model-sku-unavailable" else spec["sku"]}],
        }}
        for spec in specs
        if mode != "model-unavailable" or spec["name"] != "gpt-6-sol"
    ]))
elif args[:4] == ["cognitiveservices", "account", "deployment", "list"]:
    names = [spec["name"] for spec in specs] if new_foundry else [
        "pilot-fast", "pilot-strong",
    ]
    assert args[args.index("--name") + 1] == (
        "autodev-pilot-ai-test" if new_foundry else "testfoundry"
    )
    print(json.dumps([
        {"name": name, "properties": {"provisioningState":
            "Failed" if mode == "model-failure" and name == "gpt-6-sol" else "Succeeded"}}
        for name in names
    ]))
elif args[:3] == ["role", "definition", "list"]:
    print("11111111-1111-1111-1111-111111111111")
elif args[:2] == ["resource", "list"]:
    if mode == "environment-list-error":
        print("Environment list access denied", file=sys.stderr)
        sys.exit(3)
    if mode in {"workload-profile-environment", "legacy-environment", "environment-show-error"}:
        print("/subscriptions/test/resourceGroups/autodev-pilot/providers/Microsoft.App/managedEnvironments/autodev-pilot-sessions-env")
elif args[:2] == ["resource", "show"]:
    if mode == "environment-show-error":
        print("Environment details access denied", file=sys.stderr)
        sys.exit(3)
    print(json.dumps(None if mode == "legacy-environment" else [
        {"name": "Consumption", "workloadProfileType": "Consumption"},
    ]))
elif args[:3] == ["acr", "manifest", "show-metadata"]:
    print("sha256:" + "a" * 64)
elif args[:3] == ["deployment", "group", "show"]:
    if args[args.index("--query") + 1] == "properties.outputs":
        outputs = {
            "accountName": "autodev-pilot-ai-test",
            "accountResourceGroup": "autodev-pilot",
            "accountSubscriptionId": "11111111-1111-1111-1111-111111111111",
            "responsesEndpoint": "https://autodev-pilot-ai-test.services.ai.azure.com/api/projects/pilot/openai/v1/responses",
            "defaultModel": "gpt-6-luna",
            "responsesModels": ",".join(spec["name"] for spec in specs if spec["format"] == "OpenAI"),
        }
        if mode == "missing-foundry-output":
            del outputs["responsesEndpoint"]
        print(json.dumps({key: {"value": value} for key, value in outputs.items()}))
        sys.exit(0)
    output = args[args.index("--query") + 1].split(".")[2]
    print({
        "registryName": "pilotregistry",
        "registryServer": "pilotregistry.azurecr.io",
        "sessionPullIdentityResourceId": "/subscriptions/test/pull-identity",
        "containerAppsEnvironmentId": "/subscriptions/test/session-environment",
        "sessionPoolEndpoint": "https://pool.example",
        "publicIpName": "autodev-pilot-public-ip",
        "publicHostname": "autodev-pilot.eastus2.cloudapp.azure.com",
        "applicationUrl": "https://" + (
            os.environ.get("AUTODEV_CUSTOM_DOMAIN") or "autodev-pilot.eastus2.cloudapp.azure.com"
        ),
    }[output])
elif args[:3] == ["deployment", "group", "create"] and "infra/azure/pilot.bicepparam" in args:
    assert os.environ["AUTODEV_PUBLIC_IP_NAME"] == "autodev-pilot-public-ip"
    assert os.environ["AUTODEV_VM_SIZE"] == (
        "Standard_D2s_v7" if mode == "vm-size-override" else "Standard_D2as_v7"
    )
    assert os.environ["AUTODEV_EXISTING_OS_DISK_ID"] == (
        "/subscriptions/test/resourceGroups/autodev-pilot/providers/Microsoft.Compute/disks/existing-standard-os-disk"
        if mode == "existing-vm" else ""
    )
    if new_foundry:
        assert os.environ["AUTODEV_FOUNDRY_ACCOUNT_NAME"] == "autodev-pilot-ai-test"
        assert os.environ["AUTODEV_FOUNDRY_RESOURCE_GROUP"] == "autodev-pilot"
        assert os.environ["AUTODEV_FOUNDRY_RESPONSES_ENDPOINT"].startswith(
            "https://autodev-pilot-ai-test.services.ai.azure.com/"
        )
        assert os.environ["AUTODEV_FOUNDRY_DEFAULT_MODEL"] == "gpt-6-luna"
        assert os.environ["AUTODEV_FOUNDRY_MODELS"] == "gpt-6-luna,gpt-6-sol,gpt-5.4,gpt-5.4-mini"
        assert os.environ["AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT"] == ""
""")
    az.chmod(0o750)
    curl = tmp_path / "curl"
    curl.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$PILOT_CURL_CALLS"
exit "$PILOT_CURL_EXIT"
""")
    curl.chmod(0o750)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o750)
    calls_file = tmp_path / "calls.jsonl"
    calls_file.touch()
    curl_calls_file = tmp_path / "curl-calls.txt"
    environment = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "PILOT_AZ_CALLS": str(calls_file),
        "PILOT_CURL_CALLS": str(curl_calls_file),
        "PILOT_CURL_EXIT": "60" if mode == "tls-failure" else "0",
        "PILOT_DEPLOYMENT_MODE": mode,
        "PILOT_MODEL_MANIFEST": str(ROOT / "infra/azure/pilot/foundry-models.json"),
        "AUTODEV_FOUNDRY_MODE": "existing",
        "AUTODEV_CUSTOM_DOMAIN": custom_domain,
        "AUTODEV_FOUNDRY_ACCOUNT_NAME": "testfoundry",
        "AUTODEV_FOUNDRY_RESOURCE_GROUP": "foundry",
        "AUTODEV_FOUNDRY_SUBSCRIPTION_ID": "11111111-1111-1111-1111-111111111111",
        "AUTODEV_TENANT_ID": "11111111-1111-1111-1111-111111111111",
        "AUTODEV_FOUNDRY_RESPONSES_ENDPOINT":
            "https://test.services.ai.azure.com/api/projects/test/openai/v1/responses",
        "AUTODEV_FOUNDRY_DEFAULT_MODEL": "pilot-fast",
        "AUTODEV_FOUNDRY_MODELS": "pilot-fast,pilot-strong",
        "AUTODEV_OIDC_CLIENT_ID": "11111111-1111-1111-1111-111111111111",
        "AUTODEV_OIDC_CLIENT_SECRET": "test-secret",
        "AUTODEV_POSTGRES_PASSWORD": "test-password",
        "AUTODEV_CREDENTIAL_MASTER_KEY": "test-key",
        "AUTODEV_ADMIN_SSH_PUBLIC_KEY": "ssh-ed25519 TEST",
    }
    if mode not in {"deploy", "prepare", "tls-failure"}:
        environment.pop("AUTODEV_FOUNDRY_MODE")
        environment.update({
            "AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT": "old-image-deployment",
            "WORKBENCH_FOUNDRY_RESPONSES_ENDPOINT": "https://local-existing.invalid/responses",
            "WORKBENCH_FOUNDRY_API_KEY": "local-secret-never-copy",
        })
    if mode == "vm-size-override":
        environment["AUTODEV_VM_SIZE"] = "Standard_D2s_v7"
    if mode == "vm-invalid-size":
        environment["AUTODEV_VM_SIZE"] = "not a VM size"
    if mode == "new-vm-stale-disk":
        environment["AUTODEV_EXISTING_OS_DISK_ID"] = "/subscriptions/stale/disks/do-not-attach"
    if mode == "new-foundry":
        environment.update({
            "AUTODEV_ACCEPT_CLAUDE_MARKETPLACE_TERMS": "false",
            "AUTODEV_FOUNDRY_ANTHROPIC_ENDPOINT": "https://old-account.invalid/anthropic",
            "AUTODEV_FOUNDRY_ANTHROPIC_MODELS": "old-claude-deployment",
        })
    if mode == "provision-foundry":
        for key in (
            "AUTODEV_OIDC_CLIENT_ID", "AUTODEV_OIDC_CLIENT_SECRET",
            "AUTODEV_POSTGRES_PASSWORD", "AUTODEV_CREDENTIAL_MASTER_KEY",
            "AUTODEV_ADMIN_SSH_PUBLIC_KEY",
        ):
            environment.pop(key)
    if mode == "prepare":
        environment = {
            key: value for key, value in environment.items()
            if not key.startswith("AUTODEV_")
        }
    argument = {
        "prepare": "--prepare",
        "provision-foundry": "--provision-foundry",
    }.get(mode)
    result = subprocess.run(
        ["bash", "scripts/deploy-azure-pilot.sh", *([argument] if argument else [])],
        cwd=ROOT, env=environment, capture_output=True, text=True, check=False,
    )
    calls = [json.loads(line) for line in calls_file.read_text().splitlines()]
    if mode.startswith("existing-vm-"):
        assert result.returncode != 0
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any("infra/azure/pilot.bicepparam" in call for call in calls)
        assert not any("delete" in call or "update" in call or "start" in call for call in calls)
        messages = {
            "existing-vm-list-error": "VM list access denied",
            "existing-vm-show-error": "VM details access denied",
            "existing-vm-no-managed-disk": "refusing to replace or recreate its disk",
            "existing-vm-state-error": "VM instance view access denied",
            "existing-vm-state-missing": "current state: unknown",
            "existing-vm-deallocated": "current state: PowerState/deallocated",
        }
        assert messages[mode] in result.stderr
        return
    if mode in {
        "vm-location-restricted", "vm-missing", "vm-sku-query-error",
        "vm-arm64", "vm-no-premium", "vm-no-gen2", "vm-no-trustedlaunch",
        "vm-invalid-size",
    }:
        assert result.returncode != 0
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any(call[:3] == ["deployment", "group", "create"] for call in calls)
        assert not any(call[:2] == ["cognitiveservices", "model"] for call in calls)
        if mode == "vm-sku-query-error":
            assert "VM SKU catalog access denied" in result.stderr
        elif mode == "vm-invalid-size":
            assert "AUTODEV_VM_SIZE must be a canonical Azure VM size" in result.stderr
            assert calls == []
        else:
            assert "VM size 'Standard_D2as_v7' is unavailable or incompatible" in result.stderr
        return
    if mode in {"legacy-environment", "environment-list-error", "environment-show-error"}:
        assert result.returncode != 0
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any("infra/azure/pilot-foundation.bicepparam" in call for call in calls)
        assert not any("infra/azure/pilot.bicepparam" in call for call in calls)
        assert not any("delete" in call for call in calls)
        if mode == "legacy-environment":
            assert "Environment 'autodev-pilot-sessions-env' has no Consumption workload profile" in result.stderr
            assert "manually delete/recreate" in result.stderr
        elif mode == "environment-list-error":
            assert "Environment list access denied" in result.stderr
        else:
            assert "Environment details access denied" in result.stderr
        return
    if mode in {
        "model-unavailable", "model-version-unavailable", "model-sku-unavailable",
        "catalog-error", "model-failure", "missing-foundry-output",
    }:
        assert result.returncode != 0
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any("infra/azure/pilot.bicepparam" in call for call in calls)
        if mode in {"model-unavailable", "model-version-unavailable", "model-sku-unavailable"}:
            assert "gpt-6-sol" in result.stderr
            assert "Requested models are unavailable" in result.stderr
            assert not any("infra/azure/pilot-foundry.bicepparam" in call for call in calls)
        elif mode == "catalog-error":
            assert "Model catalog access denied" in result.stderr
        elif mode == "model-failure":
            assert "gpt-6-sol' is missing or not Succeeded" in result.stderr
        else:
            assert "Azure did not return complete pilot Foundry outputs" in result.stderr
        return
    if mode == "tls-failure":
        assert result.returncode != 0
        assert "Public HTTPS verification failed" in result.stderr
        assert len(curl_calls_file.read_text().splitlines()) == 30
        assert "HTTPS check completed" not in result.stdout
        return
    assert result.returncode == 0, result.stderr
    if mode in {"new-foundry", "provision-foundry"}:
        foundry = [call for call in calls if "infra/azure/pilot-foundry.bicepparam" in call]
        assert [call[:3] for call in foundry] == [
            ["deployment", "group", "what-if"],
            ["deployment", "group", "create"],
        ]
        assert "local-existing.invalid" not in calls_file.read_text()
        assert "local-secret-never-copy" not in calls_file.read_text()
        assert "anthropic" not in calls_file.read_text().lower()
        assert "claude" not in result.stdout.lower()
    if mode == "provision-foundry":
        assert "Dedicated pilot Foundry account: autodev-pilot-ai-test" in result.stdout
        assert "Public inference and API keys are disabled" in result.stdout
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any("infra/azure/pilot-foundation.bicepparam" in call for call in calls)
        assert not any("infra/azure/pilot.bicepparam" in call for call in calls)
        assert not curl_calls_file.exists()
        assert not any(call[:2] == ["vm", "list-skus"] for call in calls)
        return
    if mode == "prepare":
        assert "https://autodev-pilot.eastus2.cloudapp.azure.com/api/auth/callback" in result.stdout
        assert not any(call[:2] == ["acr", "build"] for call in calls)
        assert not any(call[:2] == ["cognitiveservices", "account"] for call in calls)
        assert not curl_calls_file.exists()
        assert not any(call[:2] == ["vm", "list-skus"] for call in calls)
        return
    assert calls[0][:2] == ["vm", "list-skus"]
    disk_lookup = next(index for index, call in enumerate(calls) if call[:2] == ["vm", "list"])
    first_build = next(index for index, call in enumerate(calls) if call[:2] == ["acr", "build"])
    assert disk_lookup < first_build
    if mode == "existing-vm":
        assert "Reusing existing OS disk" in result.stdout
        assert any(call[:2] == ["vm", "show"] for call in calls)
        assert any(call[:2] == ["vm", "get-instance-view"] for call in calls)
    else:
        assert not any(call[:2] == ["vm", "show"] for call in calls)
    builds = [call for call in calls if call[:2] == ["acr", "build"]]
    assert len(builds) == 3
    for build in builds[:2]:
        assert "NPM_CONFIG_REGISTRY=https://registry.npmjs.org/" in build
    assert "NEXT_PUBLIC_API_URL=" in builds[1]
    assert "WORKBENCH_API_URL=http://api:8000" in builds[1]
    pools = [call for call in calls if "infra/azure/main.bicep" in call]
    assert len(pools) == 2
    assert "networkStatus=EgressEnabled" in pools[0]
    assert "networkStatus=EgressDisabled" in pools[1]
    for pool in pools:
        assert "containerAppsEnvironmentId=/subscriptions/test/session-environment" in pool
        assert "readySessionInstances=1" in pool
        assert "maxConcurrentSessions=2" in pool
        assert "cpuCores=1" in pool
        assert "memory=2Gi" in pool
        assert "cooldownPeriodInSeconds=300" in pool
        assert any("sessionImage=pilotregistry.azurecr.io/autodev-session@sha256:" in arg
                   for arg in pool)
    runtime = [call for call in calls if "infra/azure/pilot.bicepparam" in call]
    assert runtime[0][:3] == ["deployment", "group", "what-if"]
    assert runtime[1][:3] == ["deployment", "group", "create"]
    hostname = custom_domain or "autodev-pilot.eastus2.cloudapp.azure.com"
    assert f"https://{hostname}/health" in curl_calls_file.read_text()
    assert "--insecure" not in curl_calls_file.read_text()
    assert "test-secret" not in calls_file.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_response", [False, True])
async def test_model_smoke_check_calls_both_protocols_and_rejects_empty_success(empty_response):
    script = runpy.run_path(str(ROOT / "infra/azure/pilot/check-models.py"))
    requests = []

    def handler(request):
        requests.append(request)
        if empty_response:
            return httpx.Response(200, json={})
        if request.url.path.endswith("/responses"):
            return httpx.Response(200, json={
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "OK"}]}],
            })
        return httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]})

    credential = AsyncMock()
    credential.__aenter__.return_value = credential
    credential.get_token.return_value = SimpleNamespace(token="test-token")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch.dict(script["main"].__globals__, {
        "DefaultAzureCredential": lambda: credential,
        "get_settings": lambda: SimpleNamespace(
            foundry_responses_endpoint="https://test.services.ai.azure.com/openai/v1/responses",
            foundry_anthropic_endpoint="https://test.services.ai.azure.com/anthropic",
        ),
        "list_runtime_models": AsyncMock(return_value=[
            {"provider": "foundry", "name": "pilot-fast"},
            {"provider": "foundry-anthropic", "name": "pilot-claude"},
        ]),
    }), patch("httpx.AsyncClient", return_value=client):
        if empty_response:
            with pytest.raises(RuntimeError, match="no generated text"):
                await script["main"]()
        else:
            await script["main"]()
            assert [request.url.path for request in requests] == [
                "/openai/v1/responses", "/anthropic/v1/messages",
            ]
            assert requests[1].headers["anthropic-version"] == "2023-06-01"
    assert all(request.headers["Authorization"] == "Bearer test-token" for request in requests)
