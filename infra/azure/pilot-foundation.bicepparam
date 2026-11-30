using './pilot-foundation.bicep'

param location = readEnvironmentVariable('AUTODEV_AZURE_LOCATION', 'eastus2')
param namePrefix = readEnvironmentVariable('AUTODEV_AZURE_PREFIX', 'autodev-pilot')
param publicDnsLabel = readEnvironmentVariable('AUTODEV_AZURE_DNS_LABEL', '')
param logRetentionDays = 30
