@description('Azure region for the session pool and monitoring resources.')
param location string = resourceGroup().location

@minLength(3)
@maxLength(63)
@description('Lowercase alphanumeric session pool name.')
param sessionPoolName string

@description('Resource ID of an existing Workload profiles Container Apps environment with a Consumption profile.')
param containerAppsEnvironmentId string

@description('Full image reference for docker/azure-session, pinned by digest in production.')
param sessionImage string

@description('Azure Container Registry host, for example contoso.azurecr.io.')
param registryServer string

@description('User-assigned identity resource ID with AcrPull on the registry.')
param registryIdentityResourceId string

@allowed([
  'EgressDisabled'
  'EgressEnabled'
])
param networkStatus string = 'EgressDisabled'

@description('Warm session instances to maintain. Must be less than maxConcurrentSessions.')
@minValue(1)
param readySessionInstances int = 1

@description('Maximum concurrent sessions. Must be greater than readySessionInstances.')
@minValue(2)
param maxConcurrentSessions int = 20

@minValue(300)
@maxValue(3600)
param cooldownPeriodInSeconds int = 300

@description('Whole CPU cores per session. Azure requires 2Gi of memory per CPU.')
@allowed([
  1
  2
])
param cpuCores int = 1

@description('Use 2Gi for one CPU or 4Gi for two CPUs. Defaults to the matching size.')
@allowed([
  '2Gi'
  '4Gi'
])
param memory string = cpuCores == 1 ? '2Gi' : '4Gi'

@description('Log Analytics retention in days.')
@minValue(30)
param logRetentionDays int = 30

param tags object = {}

var logWorkspaceName = length(sessionPoolName) <= 58
  ? '${sessionPoolName}-logs'
  : '${take(sessionPoolName, 44)}-${uniqueString(resourceGroup().id, sessionPoolName)}-logs'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: take(logWorkspaceName, 63)
  location: location
  tags: tags
  properties: {
    retentionInDays: logRetentionDays
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

resource sessionPool 'Microsoft.App/sessionPools@2026-07-01' = {
  name: sessionPoolName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${registryIdentityResourceId}': {}
    }
  }
  properties: {
    environmentId: containerAppsEnvironmentId
    containerType: 'CustomContainer'
    poolManagementType: 'Dynamic'
    scaleConfiguration: {
      maxConcurrentSessions: maxConcurrentSessions
      readySessionInstances: readySessionInstances
    }
    dynamicPoolConfiguration: {
      lifecycleConfiguration: {
        lifecycleType: 'Timed'
        cooldownPeriodInSeconds: cooldownPeriodInSeconds
      }
    }
    sessionNetworkConfiguration: {
      status: networkStatus
    }
    customContainerTemplate: {
      registryCredentials: {
        server: registryServer
        identity: registryIdentityResourceId
      }
      ingress: {
        targetPort: 8080
      }
      containers: [
        {
          name: 'autodev-session'
          image: sessionImage
          resources: {
            cpu: cpuCores
            memory: memory
          }
          probes: [
            {
              type: 'Startup'
              httpGet: {
                path: '/ready'
                port: 8080
                scheme: 'HTTP'
              }
              periodSeconds: 5
              timeoutSeconds: 2
              failureThreshold: 30
              successThreshold: 1
            }
            {
              type: 'Liveness'
              httpGet: {
                path: '/health'
                port: 8080
                scheme: 'HTTP'
              }
              initialDelaySeconds: 10
              periodSeconds: 15
              timeoutSeconds: 2
              failureThreshold: 3
              successThreshold: 1
            }
          ]
        }
      ]
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'session-pool-logs'
  scope: sessionPool
  properties: {
    workspaceId: logs.id
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
  }
}

resource readyCapacityAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = if (readySessionInstances > 0) {
  name: '${sessionPoolName}-no-ready-sessions'
  location: 'global'
  tags: tags
  properties: {
    description: 'The Autodev session pool has no ready session capacity.'
    severity: 2
    enabled: true
    scopes: [sessionPool.id]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    autoMitigate: true
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'NoReadySessions'
          metricNamespace: 'Microsoft.App/sessionPools'
          metricName: 'PoolReadyPodCount'
          operator: 'LessThan'
          threshold: 1
          timeAggregation: 'Average'
          criterionType: 'StaticThresholdCriterion'
        }
      ]
    }
    actions: []
  }
}

output sessionPoolId string = sessionPool.id
output sessionPoolEndpoint string = sessionPool.properties.poolManagementEndpoint
output logAnalyticsWorkspaceId string = logs.id