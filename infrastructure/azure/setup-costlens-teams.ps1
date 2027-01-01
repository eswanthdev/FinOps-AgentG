<#
.SYNOPSIS
  Registers the CostLens bot for Microsoft Teams ("Ask in Teams").

.DESCRIPTION
  Run this on your own computer, in PowerShell, with the Azure CLI installed (https://aka.ms/installazurecli).
  It asks for every value it needs. You sign in to Azure in the browser as yourself.

  What it creates, in this order (each step says what it is about to do and waits for Y):
    1. An app registration for the bot, for your tenant only (single tenant), and its service principal
    2. An Azure Bot resource (free tier F0) whose messaging address is https://<your CostLens address>/api/teams/messages,
       with the Microsoft Teams channel switched on
    3. A client secret for the bot, stored straight in AWS Secrets Manager (needs the AWS CLI and your AWS profile)

  The bot gets no Microsoft Graph permission and no Azure role: it can only receive the messages people send it and reply.
  It deletes nothing. The client secret is never printed and never written to disk outside a temporary file
  that is removed straight after use.

  Afterwards, give Claude the two ids it prints (neither is a secret). CostLens then switches Teams on and makes the
  Teams app package you upload in Teams.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

function Ask($prompt, $default) {
    $suffix = if ($default) { " [$default]" } else { "" }
    $value = Read-Host "$prompt$suffix"
    if ([string]::IsNullOrWhiteSpace($value)) { $value = $default }
    if ([string]::IsNullOrWhiteSpace($value)) { throw "$prompt is required." }
    return $value.Trim()
}

function Confirm-Step($text) {
    Write-Host ""
    Write-Host "NEXT: $text" -ForegroundColor Cyan
    $answer = Read-Host "Go ahead? (Y/N)"
    return $answer -match '^[Yy]'
}

function AzCli {
    # Run the Azure CLI and stop on any failure. Errors are shown as the CLI prints them.
    $ErrorActionPreference = "Continue"
    $output = & az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args[0..1] -join ' ') failed (see the message above)." }
    return $output
}

function AzTry {
    # Run the Azure CLI without stopping; the exit code is left in $script:AzExit.
    $ErrorActionPreference = "Continue"
    $output = & az @args 2>$null
    $script:AzExit = $LASTEXITCODE
    return $output
}

function Write-Utf8File($path, $text) {
    # No byte-order mark: the AWS CLI reads this file as plain UTF-8.
    [System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))
}

# ------------------------------------------------------------------ checks
if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw "The Azure CLI is not installed. Install it from https://aka.ms/installazurecli and open a new PowerShell window."
}

Write-Host "CostLens: register the bot for Microsoft Teams" -ForegroundColor Green
Write-Host "Values in [brackets] are defaults; press Enter to keep them."
Write-Host ""

$TenantId       = Ask "Tenant (directory) ID of the Teams you want to ask from" ""
$SubscriptionId = Ask "Azure subscription ID that holds the (free) bot resource" ""
$ResourceGroup  = Ask "Resource group name" "costlens"
$Location       = Ask "Azure Region for the resource group, if it has to be created" "centralindia"
$BotName        = Ask "Bot resource name (4-42 letters, digits, - and _; unique in Azure)" "costlens-bot"
$Site           = (Ask "CostLens address, without https://" "costlens.cloudaip.com").ToLower()

if ($TenantId -notmatch '^[0-9a-fA-F-]{36}$') { throw "The tenant ID is 36 characters, like 00000000-0000-0000-0000-000000000000." }
if ($BotName -notmatch '^[A-Za-z0-9_-]{4,42}$') { throw "The bot name must be 4-42 letters, digits, - and _." }
if ($Site -notmatch '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$') { throw "Give the address as a host name, for example costlens.example.com." }
$Endpoint = "https://$Site/api/teams/messages"

# ------------------------------------------------------------------ sign in
Write-Host ""
Write-Host "Signing in to Azure in your browser (as yourself)..."
AzCli login --tenant $TenantId --output none
AzCli account set --subscription $SubscriptionId
$account = (AzCli account show --output json) -join "`n" | ConvertFrom-Json
Write-Host "Signed in as $($account.user.name) on subscription '$($account.name)'."

$state = AzCli provider show --namespace Microsoft.BotService --query registrationState --output tsv
if ($state -ne "Registered") {
    Write-Host "Registering resource provider Microsoft.BotService..."
    AzCli provider register --namespace Microsoft.BotService --wait --output none
}

# ------------------------------------------------------------------ 1. app registration
$AppId = $null
if (Confirm-Step "create the app registration '$BotName' for this tenant only, and its service principal") {
    $AppId = AzTry ad app list --display-name $BotName --query "[0].appId" --output tsv
    if ($AppId) {
        Write-Host "  An app registration named '$BotName' already exists ($AppId); it is used as it is."
    } else {
        $AppId = AzCli ad app create --display-name $BotName --sign-in-audience AzureADMyOrg --query appId --output tsv
        Write-Host "  App registration created: $AppId"
    }
    AzTry ad sp show --id $AppId --output none | Out-Null
    if ($script:AzExit -ne 0) { AzCli ad sp create --id $AppId --output none }
}
if (-not $AppId) { throw "Without the app registration there is nothing to connect. Nothing was created." }

# ------------------------------------------------------------------ 2. bot resource and Teams channel
if (Confirm-Step "create the Azure Bot '$BotName' (free tier F0) that sends Teams messages to $Endpoint, and switch on its Teams channel") {
    AzTry group show --name $ResourceGroup --output none | Out-Null
    if ($script:AzExit -ne 0) { AzCli group create --name $ResourceGroup --location $Location --tags app=costlens --output none }
    AzTry bot show --name $BotName --resource-group $ResourceGroup --output none | Out-Null
    if ($script:AzExit -eq 0) {
        AzCli bot update --name $BotName --resource-group $ResourceGroup --endpoint $Endpoint --output none
        Write-Host "  The bot already exists; its messaging address is now $Endpoint."
    } else {
        AzCli bot create --name $BotName --resource-group $ResourceGroup --app-type SingleTenant --appid $AppId --tenant-id $TenantId `
            --endpoint $Endpoint --sku F0 --display-name "CostLens" --description "Ask CostLens about cloud cost" --output none
        Write-Host "  Bot created."
    }
    AzTry bot msteams show --name $BotName --resource-group $ResourceGroup --output none | Out-Null
    if ($script:AzExit -ne 0) { AzCli bot msteams create --name $BotName --resource-group $ResourceGroup --output none }
    Write-Host "  Teams channel is on."
}

# ------------------------------------------------------------------ 3. secret to AWS Secrets Manager
$SecretName = $null
if ((Get-Command aws -ErrorAction SilentlyContinue) -and (Confirm-Step "make a client secret for the bot (valid 1 year) and store it in AWS Secrets Manager (us-east-1). Adds a secret, about 0.40 USD a month")) {
    $SecretName = Ask "Secret name" "costlens/teams-bot"
    $AwsProfile = Ask "AWS CLI profile" "default"
    $plain = AzCli ad app credential reset --id $AppId --years 1 --append --display-name "costlens" --query password --output tsv
    $payload = @{ tenant_id = $TenantId; client_id = $AppId; client_secret = "$plain" } | ConvertTo-Json -Compress
    $plain = $null
    $secretFile = New-TemporaryFile
    try {
        Write-Utf8File $secretFile $payload
        $payload = $null
        $ErrorActionPreference = "Continue"
        & aws secretsmanager describe-secret --secret-id $SecretName --region us-east-1 --profile $AwsProfile --output text --query ARN 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            & aws secretsmanager put-secret-value --secret-id $SecretName --region us-east-1 --profile $AwsProfile --secret-string "file://$secretFile" --output text --query ARN
        } else {
            & aws secretsmanager create-secret --name $SecretName --region us-east-1 --profile $AwsProfile `
                --description "CostLens bot for Microsoft Teams" --secret-string "file://$secretFile" --output text --query ARN
        }
        $awsExit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($awsExit -ne 0) { throw "Storing the secret in AWS failed. Nothing else was changed in AWS." }
    } finally { Remove-Item $secretFile -Force -ErrorAction SilentlyContinue }
    Write-Host "  Secret stored."
} else {
    Write-Host ""
    Write-Host "No secret was made. Make one later with: az ad app credential reset --id $AppId --years 1 --append" -ForegroundColor Yellow
    Write-Host "and put it straight into AWS Secrets Manager as {""client_secret"": ""...""}. Never paste it in chat or commit it."
}

# ------------------------------------------------------------------ summary (no secrets)
Write-Host ""
Write-Host "Done. Send these values to Claude (none of them is a secret):" -ForegroundColor Green
[ordered]@{
    teams_app_id    = $AppId
    teams_tenant_id = $TenantId
    secret_name     = $SecretName
    messaging_url   = $Endpoint
} | Format-List
