using './pilot.bicep'

param location = readEnvironmentVariable('AUTODEV_AZURE_LOCATION', 'eastus2')
param namePrefix = readEnvironmentVariable('AUTODEV_AZURE_PREFIX', 'autodev-pilot')
param publicIpName = readEnvironmentVariable('AUTODEV_PUBLIC_IP_NAME')
param customDomain = readEnvironmentVariable('AUTODEV_CUSTOM_DOMAIN', '')

param registryName = readEnvironmentVariable('AUTODEV_REGISTRY_NAME')
param apiImage = readEnvironmentVariable('AUTODEV_API_IMAGE')
param webImage = readEnvironmentVariable('AUTODEV_WEB_IMAGE')

param sessionPoolName = readEnvironmentVariable('AUTODEV_SESSION_POOL_NAME')
param sessionPoolEndpoint = readEnvironmentVariable('AUTODEV_SESSION_POOL_ENDPOINT')
param sessionExecutorRoleDefinitionId = readEnvironmentVariable('AUTODEV_SESSION_EXECUTOR_ROLE_ID')
param sessionPoolNetworkMode = 'bridge'
param noEgressSessionPoolName = readEnvironmentVariable('AUTODEV_NO_EGRESS_SESSION_POOL_NAME')
param noEgressSessionPoolEndpoint = readEnvironmentVariable('AUTODEV_NO_EGRESS_SESSION_POOL_ENDPOINT')

param foundryResponsesEndpoint = readEnvironmentVariable('AUTODEV_FOUNDRY_RESPONSES_ENDPOINT')
param foundryDefaultModel = readEnvironmentVariable('AUTODEV_FOUNDRY_DEFAULT_MODEL')
param foundryModels = split(readEnvironmentVariable('AUTODEV_FOUNDRY_MODELS'), ',')
param foundryImageGenerationDeployment = readEnvironmentVariable('AUTODEV_FOUNDRY_IMAGE_GENERATION_DEPLOYMENT', '')
param foundryReasoningSummary = readEnvironmentVariable('AUTODEV_FOUNDRY_REASONING_SUMMARY', '')
param modelPricing = json(readEnvironmentVariable('AUTODEV_MODEL_PRICING_JSON', '{}'))
param foundryAccountName = readEnvironmentVariable('AUTODEV_FOUNDRY_ACCOUNT_NAME')
param foundryAccountResourceGroupName = readEnvironmentVariable('AUTODEV_FOUNDRY_RESOURCE_GROUP')
param foundryAccountSubscriptionId = readEnvironmentVariable('AUTODEV_FOUNDRY_SUBSCRIPTION_ID')
param foundryRoleDefinitionId = readEnvironmentVariable('AUTODEV_FOUNDRY_ROLE_ID')

param tenantId = readEnvironmentVariable('AUTODEV_TENANT_ID')
param oidcClientId = readEnvironmentVariable('AUTODEV_OIDC_CLIENT_ID')
param oidcAudience = readEnvironmentVariable('AUTODEV_OIDC_CLIENT_ID')
param oidcClientSecret = readEnvironmentVariable('AUTODEV_OIDC_CLIENT_SECRET')

param postgresPassword = readEnvironmentVariable('AUTODEV_POSTGRES_PASSWORD')
param credentialMasterKey = readEnvironmentVariable('AUTODEV_CREDENTIAL_MASTER_KEY')
param adminUsername = 'azureuser'
param adminSshPublicKey = readEnvironmentVariable('AUTODEV_ADMIN_SSH_PUBLIC_KEY')
param vmSize = readEnvironmentVariable('AUTODEV_VM_SIZE', 'Standard_D2as_v7')
param osDiskSizeGb = 128
param existingOsDiskId = readEnvironmentVariable('AUTODEV_EXISTING_OS_DISK_ID', '')
