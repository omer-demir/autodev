type modelDeployment = {
  name: string
  format: 'OpenAI'
  model: string
  version: string
  sku: 'GlobalStandard'
  @minValue(1)
  capacity: int
}

type modelConfiguration = {
  defaultModel: string
  deployments: modelDeployment[]
}

param location string = resourceGroup().location

@minLength(5)
@maxLength(18)
param namePrefix string = 'autodev-pilot'

@description('Pinned pilot deployments. Only model selections, never local endpoints or credentials, belong in this file.')
param modelConfig modelConfiguration = loadJsonContent('./pilot/foundry-models.json')

var accountName = '${namePrefix}-ai-${uniqueString(resourceGroup().id, namePrefix)}'
var projectName = '${namePrefix}-project'
var tags = {
  workload: 'autodev'
  environment: 'pilot'
}

resource account 'Microsoft.CognitiveServices/accounts@2025-10-01-preview' = {
  name: accountName
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    customSubDomainName: accountName
    allowProjectManagement: true
    publicNetworkAccess: 'Disabled'
    disableLocalAuth: true
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-10-01-preview' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: 'AutoDev Pilot'
    description: 'Dedicated pilot models; isolated from local development Foundry resources.'
  }
}

@batchSize(1)
resource deployments 'Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview' = [for spec in modelConfig.deployments: {
  parent: account
  name: spec.name
  sku: {
    name: spec.sku
    capacity: spec.capacity
  }
  properties: {
    model: {
      format: spec.format
      name: spec.model
      version: spec.version
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [
    project
  ]
}]

var projectEndpoint = 'https://${account.name}.services.ai.azure.com/api/projects/${project.name}'
output accountName string = account.name
output accountResourceGroup string = resourceGroup().name
output accountSubscriptionId string = subscription().subscriptionId
output projectEndpoint string = projectEndpoint
output responsesEndpoint string = '${projectEndpoint}/openai/v1/responses'
output defaultModel string = modelConfig.defaultModel
output responsesModels string = join(map(modelConfig.deployments, spec => spec.name), ',')
