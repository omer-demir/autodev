using './pilot-foundry.bicep'

param location = readEnvironmentVariable('AUTODEV_FOUNDRY_LOCATION', readEnvironmentVariable('AUTODEV_AZURE_LOCATION', 'eastus2'))
param namePrefix = readEnvironmentVariable('AUTODEV_AZURE_PREFIX', 'autodev-pilot')
