<#
.SYNOPSIS
  Connects one Azure subscription to CostLens.

.DESCRIPTION
  Run this on your own computer, in PowerShell, with the Azure CLI installed (https://aka.ms/installazurecli).
  It asks for every value it needs. You sign in to Azure in the browser as yourself; no setup key is needed.

  What it creates, in this order (each step says what it is about to do and waits for Y):
    1. Resource group and storage account for the exports (Standard LRS, HTTPS only, TLS 1.2, no anonymous access)
    2. A container for the exports
    3. A daily Cost Management "Actual cost" export, month to date (Parquet, or CSV if Parquet is not offered), and runs it once now
    4. A read-only identity for CostLens, "costlens-reader":
         - Storage Blob Data Reader on the export container only
         - Reader on the subscription (for Azure Advisor recommendations)
    5. Optional: stores the reader's secret in AWS Secrets Manager (needs the AWS CLI and your AWS profile)

  It deletes nothing. The client secret is never printed and never written to disk outside a temporary file
  that is removed straight after use.

  Azure Advisor has no scheduled export; CostLens will read it through the Advisor API with the Reader role.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ApiVersion = "2025-03-01"   # Cost Management exports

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
    # No byte-order mark: the Azure and AWS CLIs read these files as plain UTF-8.
    [System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))
}

function Retry($what, [scriptblock]$block) {
    # New identities take a little while to appear everywhere in Entra ID.
    for ($i = 1; $i -le 6; $i++) {
        try { return & $block } catch {
            if ($i -eq 6) { throw }
            Write-Host "  $what not ready yet, waiting 15 s ($i/6)..."
            Start-Sleep -Seconds 15
        }
    }
}

# ------------------------------------------------------------------ checks
if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw "The Azure CLI is not installed. Install it from https://aka.ms/installazurecli and open a new PowerShell window."
}

Write-Host "CostLens: connect an Azure subscription" -ForegroundColor Green
Write-Host "Values in [brackets] are defaults; press Enter to keep them."
Write-Host ""

$TenantId       = Ask "Tenant (directory) ID" "b6ad3b74-02d8-4bab-a4fb-1b6607a159b9"
$SubscriptionId = Ask "Subscription ID" "a54bc50d-aed4-4161-811c-f62db29603ad"
$Location       = Ask "Azure Region for the storage account" "centralindia"
$ResourceGroup  = Ask "Resource group name" "costlens"
$StorageAccount = (Ask "Storage account name (3-24 lowercase letters and digits, unique in Azure)" "costlensstrg").ToLower()
$Container      = Ask "Container name (lowercase letters, digits and hyphens)" "costlensstrg"
$ExportName     = Ask "Export name" "costlens"
$ReaderName     = Ask "Name of the read-only identity for CostLens" "costlens-reader"

if ($StorageAccount -notmatch '^[a-z0-9]{3,24}$') { throw "Storage account name must be 3-24 lowercase letters and digits." }
if ($Container -notmatch '^[a-z0-9](?!.*--)[a-z0-9-]{1,61}[a-z0-9]$') { throw "Container name must be 3-63 lowercase letters, digits and single hyphens." }

# ------------------------------------------------------------------ sign in
Write-Host ""
Write-Host "Signing in to Azure in your browser (as yourself)..."
AzCli login --tenant $TenantId --output none
AzCli account set --subscription $SubscriptionId
$account = (AzCli account show --output json) -join "`n" | ConvertFrom-Json
Write-Host "Signed in as $($account.user.name) on subscription '$($account.name)'."

$Scope       = "/subscriptions/$SubscriptionId"
$StorageId   = "$Scope/resourceGroups/$ResourceGroup/providers/Microsoft.Storage/storageAccounts/$StorageAccount"
$ContainerId = "$StorageId/blobServices/default/containers/$Container"

# Exports and storage need these providers registered on the subscription.
foreach ($ns in "Microsoft.Storage", "Microsoft.CostManagementExports") {
    $state = AzCli provider show --namespace $ns --query registrationState --output tsv
    if ($state -ne "Registered") {
        Write-Host "Registering resource provider $ns..."
        AzCli provider register --namespace $ns --wait --output none
    }
}

# ------------------------------------------------------------------ 1. storage
if (Confirm-Step "create resource group '$ResourceGroup' and storage account '$StorageAccount' in $Location") {
    AzCli group create --name $ResourceGroup --location $Location --tags app=costlens --output none
    $exists = AzTry storage account show --name $StorageAccount --resource-group $ResourceGroup --query id --output tsv
    if (-not $exists) {
        $free = AzCli storage account check-name --name $StorageAccount --query nameAvailable --output tsv
        if ($free -ne "true") { throw "The storage account name '$StorageAccount' is already taken in Azure. Run the script again with another name, such as ${StorageAccount}01." }
        AzCli storage account create --name $StorageAccount --resource-group $ResourceGroup --location $Location `
            --sku Standard_LRS --kind StorageV2 --https-only true --min-tls-version TLS1_2 `
            --allow-blob-public-access false --tags app=costlens --output none
        Write-Host "  Storage account created."
    } else {
        Write-Host "  Storage account already exists; left as it is."
    }
}

# ------------------------------------------------------------------ 2. container
if (Confirm-Step "create container '$Container'") {
    # Management-plane call: works with your subscription role, no storage data role needed.
    $containerFile = New-TemporaryFile
    try {
        Write-Utf8File $containerFile '{"properties":{"publicAccess":"None"}}'
        AzCli rest --method put --url "https://management.azure.com$($ContainerId)?api-version=2023-05-01" --body "@$containerFile" --headers "Content-Type=application/json" --output none
    } finally { Remove-Item $containerFile -Force -ErrorAction SilentlyContinue }
    Write-Host "  Container ready."
}

# ------------------------------------------------------------------ 3. actual cost export
# Pay-as-you-go subscriptions do not support FOCUS exports, so this is the daily "Actual cost" export.
function New-CostExport($type, $format, $compression, [switch]$ShowError) {
    $from = (Get-Date).ToUniversalTime().AddMinutes(10).ToString("yyyy-MM-ddTHH:mm:ssZ")
    $to   = (Get-Date).ToUniversalTime().AddYears(5).ToString("yyyy-MM-ddTHH:mm:ssZ")
    $body = @{
        properties = @{
            format                = $format
            compressionMode       = $compression
            dataOverwriteBehavior = "OverwritePreviousReport"
            partitionData         = $true
            exportDescription     = "CostLens: daily actual cost and usage, month to date"
            definition            = @{
                type      = $type
                timeframe = "MonthToDate"
                dataSet   = @{ granularity = "Daily" }
            }
            deliveryInfo          = @{ destination = @{ type = "AzureBlob"; resourceId = $StorageId; container = $Container; rootFolderPath = "actual" } }
            schedule              = @{ status = "Active"; recurrence = "Daily"; recurrencePeriod = @{ from = $from; to = $to } }
        }
    } | ConvertTo-Json -Depth 10
    $bodyFile = New-TemporaryFile
    try {
        Write-Utf8File $bodyFile $body
        $url = "https://management.azure.com$Scope/providers/Microsoft.CostManagement/exports/$($ExportName)?api-version=$ApiVersion"
        if ($ShowError) {   # prints Azure's message and stops
            AzCli rest --method put --url $url --body "@$bodyFile" --headers "Content-Type=application/json" --output none | Out-Null
            return $true
        }
        AzTry rest --method put --url $url --body "@$bodyFile" --headers "Content-Type=application/json" --output none | Out-Null
        return $script:AzExit -eq 0
    } finally { Remove-Item $bodyFile -Force -ErrorAction SilentlyContinue }
}

if (Confirm-Step "create the daily Actual cost export '$ExportName' (month to date) and run it once now. Answer N if an export to this storage account already exists") {
    # Pay-as-you-go ("WebDirect") subscriptions refuse ActualCost through the API; their "usage only" export is type Usage.
    $created = $null
    foreach ($try in @(@("ActualCost", "Parquet", "snappy"), @("Usage", "Parquet", "snappy"), @("Usage", "Csv", "gzip"))) {
        if (New-CostExport $try[0] $try[1] $try[2]) { $created = $try; break }
    }
    if ($created) {
        Write-Host "  Export created ($($created[0]), $($created[1]))."
        $runUrl = "https://management.azure.com$Scope/providers/Microsoft.CostManagement/exports/$($ExportName)/run?api-version=$ApiVersion"
        AzTry rest --method post --url $runUrl --output none | Out-Null
        if ($script:AzExit -eq 0) { Write-Host "  First run started. Files usually appear within a few hours." }
        else { Write-Host "  The first run could not start now; the daily schedule will run it." -ForegroundColor Yellow }
    } else {
        Write-Host "  The export could not be created. Azure's message follows; the next steps still run." -ForegroundColor Yellow
        try { New-CostExport "Usage" "Csv" "gzip" -ShowError | Out-Null } catch { Write-Host "  $($_.Exception.Message)" -ForegroundColor Yellow }
        Write-Host "  You can create the export in the portal instead: Cost Management > Exports > Create." -ForegroundColor Yellow
    }
}

# ------------------------------------------------------------------ 4. read-only identity
$ReaderAppId = $null
$ReaderSecret = $null
if (Confirm-Step "create the read-only identity '$ReaderName' (Storage Blob Data Reader on the container, Reader on the subscription)") {
    $sp = (AzCli ad sp create-for-rbac --name $ReaderName --years 1 --output json) -join "`n" | ConvertFrom-Json
    $ReaderAppId = $sp.appId
    $ReaderSecret = ConvertTo-SecureString $sp.password -AsPlainText -Force
    $sp = $null
    Write-Host "  Identity created: client ID $ReaderAppId (secret valid for 1 year, not shown)."
    Retry "Role assignment" { AzCli role assignment create --assignee $ReaderAppId --role "Storage Blob Data Reader" --scope $ContainerId --output none }
    Retry "Role assignment" { AzCli role assignment create --assignee $ReaderAppId --role "Reader" --scope $Scope --output none }
    Write-Host "  Roles assigned."
}

# ------------------------------------------------------------------ 5. secret to AWS Secrets Manager
$SecretName = $null
if ($ReaderSecret) {
    if ((Get-Command aws -ErrorAction SilentlyContinue) -and (Confirm-Step "store the reader's secret in AWS Secrets Manager (us-east-1). Adds a secret, about 0.40 USD a month")) {
        $SecretName = Ask "Secret name" "costlens/azure-reader"
        $AwsProfile = Ask "AWS CLI profile" "default"
        $plain = [System.Net.NetworkCredential]::new("", $ReaderSecret).Password
        $payload = @{ tenant_id = $TenantId; client_id = $ReaderAppId; client_secret = $plain } | ConvertTo-Json -Compress
        $plain = $null
        $secretFile = New-TemporaryFile
        try {
            Write-Utf8File $secretFile $payload
            $payload = $null
            $ErrorActionPreference = "Continue"
            & aws secretsmanager create-secret --name $SecretName --region us-east-1 --profile $AwsProfile `
                --description "CostLens read-only Azure identity" --secret-string "file://$secretFile" --output text --query ARN
            $awsExit = $LASTEXITCODE
            $ErrorActionPreference = "Stop"
            if ($awsExit -ne 0) { throw "Storing the secret in AWS failed. Nothing else was changed in AWS." }
        } finally { Remove-Item $secretFile -Force -ErrorAction SilentlyContinue }
        Write-Host "  Secret stored."
    } else {
        Write-Host ""
        Write-Host "The secret was not stored. Reset it later with: az ad app credential reset --id $ReaderAppId --years 1" -ForegroundColor Yellow
        Write-Host "and put it straight into AWS Secrets Manager. Never paste it in chat or commit it."
    }
    $ReaderSecret = $null
}

# ------------------------------------------------------------------ summary (no secrets)
Write-Host ""
Write-Host "Done. Send these values to Claude (none of them is a secret):" -ForegroundColor Green
[ordered]@{
    tenant_id        = $TenantId
    subscription_id  = $SubscriptionId
    location         = $Location
    resource_group   = $ResourceGroup
    storage_account  = $StorageAccount
    container        = $Container
    export_name      = $ExportName
    export_folder    = "actual"
    reader_client_id = $ReaderAppId
    aws_secret_name  = $SecretName
} | ConvertTo-Json
