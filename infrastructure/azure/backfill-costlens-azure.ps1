<#
.SYNOPSIS
  Loads past months of Azure costs into CostLens.

.DESCRIPTION
  The daily CostLens export covers the current month only. This script asks Azure to run that same export once for each
  past month you choose. Azure writes each month into its own dated folder next to the daily files, for example
  <container>/<folder>/<export>/20261101-20261130/, and the CostLens jobs function copies every new month within an hour.

  Run this on your own computer, in PowerShell, with the Azure CLI installed (https://aka.ms/installazurecli).
  You sign in to Azure in the browser as yourself.

  It changes nothing in the export's settings and deletes nothing. Months before the subscription existed, or older than
  Azure keeps, are reported and skipped. Cost Management allows about 10 runs a minute; when Azure says to slow down,
  the script waits a minute and tries the same month again.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ApiVersion = "2025-03-01"   # Cost Management exports

function Ask($prompt, $default, [switch]$Optional) {
    $suffix = if ($default) { " [$default]" } else { "" }
    $value = Read-Host "$prompt$suffix"
    if ([string]::IsNullOrWhiteSpace($value)) { $value = $default }
    if ([string]::IsNullOrWhiteSpace($value)) {
        if ($Optional) { return "" }
        throw "$prompt is required."
    }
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

function Write-Utf8File($path, $text) {
    # No byte-order mark: the Azure CLI reads these files as plain UTF-8.
    [System.IO.File]::WriteAllText($path, $text, [System.Text.UTF8Encoding]::new($false))
}

function Start-MonthRun($runUrl, [datetime]$first) {
    # One run of the export for one calendar month (UTC). Returns $true when Azure accepted it.
    $last = $first.AddMonths(1).AddSeconds(-1)
    $yesterday = (Get-Date).ToUniversalTime().Date.AddSeconds(-1)
    if ($last -gt $yesterday) { $last = $yesterday }
    $body = @{ timePeriod = @{ from = $first.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); to = $last.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") } } | ConvertTo-Json -Depth 5
    $bodyFile = New-TemporaryFile
    try {
        Write-Utf8File $bodyFile $body
        for ($try = 1; $try -le 6; $try++) {
            $ErrorActionPreference = "Continue"
            $output = & az rest --method post --url $runUrl --body "@$bodyFile" --headers "Content-Type=application/json" --output none 2>&1
            $exit = $LASTEXITCODE
            $ErrorActionPreference = "Stop"
            if ($exit -eq 0) { return $true }
            $message = ($output | ForEach-Object { "$_" }) -join " "
            if ($message -match '429|TooManyRequests|Too Many Requests|throttl') {
                Write-Host "    Azure asked to slow down; waiting 60 s ($try/6)..."
                Start-Sleep -Seconds 60
                continue
            }
            Write-Host "    Not started: $($message.Trim())" -ForegroundColor Yellow
            return $false
        }
        Write-Host "    Not started: Azure kept asking to slow down. Run the script again later for this month." -ForegroundColor Yellow
        return $false
    } finally { Remove-Item $bodyFile -Force -ErrorAction SilentlyContinue }
}

# ------------------------------------------------------------------ checks
if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw "The Azure CLI is not installed. Install it from https://aka.ms/installazurecli and open a new PowerShell window."
}

Write-Host "CostLens: load past months of Azure costs" -ForegroundColor Green
Write-Host "Values in [brackets] are defaults; press Enter to keep them."
Write-Host ""

# ------------------------------------------------------------------ sign in
$TenantId = Ask "Tenant (directory) ID, or Enter to use your usual directory" "" -Optional
Write-Host ""
Write-Host "Signing in to Azure in your browser (as yourself)..."
if ($TenantId) { AzCli login --tenant $TenantId --output none } else { AzCli login --output none }
$current = (AzCli account show --query id --output tsv)
$SubscriptionId = Ask "Subscription ID" $current
AzCli account set --subscription $SubscriptionId
$account = (AzCli account show --output json) -join "`n" | ConvertFrom-Json
Write-Host "Signed in as $($account.user.name) on subscription '$($account.name)'."
$Scope = "/subscriptions/$SubscriptionId"

# ------------------------------------------------------------------ the daily export to reuse
$list = (AzCli rest --method get --url "https://management.azure.com$Scope/providers/Microsoft.CostManagement/exports?api-version=$ApiVersion" --output json) -join "`n" | ConvertFrom-Json
$exports = @($list.value)
if ($exports.Count -eq 0) { throw "This subscription has no Cost Management export. Run setup-costlens-azure.ps1 first." }

Write-Host ""
Write-Host "Exports on this subscription:"
$daily = $null
foreach ($e in $exports) {
    $p = $e.properties
    $dest = $p.deliveryInfo.destination
    $storage = if ($dest.resourceId) { ($dest.resourceId -split '/')[-1] } else { "" }
    Write-Host ("  {0}  ({1}, {2}) -> {3}/{4}/{5}" -f $e.name, $p.definition.type, $p.definition.timeframe, $storage, $dest.container, $dest.rootFolderPath)
    if (-not $daily -and $p.definition.type -eq "ActualCost" -and $p.definition.timeframe -eq "MonthToDate") { $daily = $e.name }
}
$ExportName = Ask "Export that CostLens reads (the daily Actual cost export)" $daily
$export = $exports | Where-Object { $_.name -eq $ExportName } | Select-Object -First 1
if (-not $export) { throw "No export named '$ExportName' on this subscription." }
if ($export.properties.definition.type -ne "ActualCost") {
    throw "'$ExportName' exports $($export.properties.definition.type); CostLens reads the Actual cost export."
}
$dest = $export.properties.deliveryInfo.destination
$folder = (@($dest.rootFolderPath, $ExportName) | Where-Object { $_ }) -join "/"
Write-Host ""
Write-Host "Past months will be written to container '$($dest.container)', folder '$folder/<dates>/'."
Write-Host "In AWS, the costlens stack's AzurePrefix must be '$folder' for CostLens to read them." -ForegroundColor Cyan

# ------------------------------------------------------------------ months
$monthsText = Ask "How many past months to load (1-36)" "12"
$months = 0
if (-not [int]::TryParse($monthsText, [ref]$months) -or $months -lt 1 -or $months -gt 36) { throw "Choose a number from 1 to 36." }
$thisMonth = [datetime]::SpecifyKind((Get-Date).ToUniversalTime().Date, [DateTimeKind]::Utc)
$thisMonth = $thisMonth.AddDays(1 - $thisMonth.Day)
$wanted = @(1..$months | ForEach-Object { $thisMonth.AddMonths(-$_) })   # newest first, so last month is ready soonest
$range = "$($wanted[-1].ToString('MMM yyyy')) to $($wanted[0].ToString('MMM yyyy'))"

$runUrl = "https://management.azure.com$Scope/providers/Microsoft.CostManagement/exports/$($ExportName)/run?api-version=$ApiVersion"
$started = @()
$skipped = @()
if (Confirm-Step "run export '$ExportName' once for each month from $range ($months runs; the daily schedule is not changed)") {
    foreach ($first in $wanted) {
        $label = $first.ToString("yyyy-MM")
        Write-Host "  $label ..."
        if (Start-MonthRun $runUrl $first) { $started += $label; Write-Host "    Started." } else { $skipped += $label }
    }
}

# ------------------------------------------------------------------ summary
Write-Host ""
if ($started.Count) {
    Write-Host "Started $($started.Count) month(s): $($started -join ', ')." -ForegroundColor Green
    Write-Host "Azure usually writes the files within a few hours. CostLens copies each new month within an hour after that,"
    Write-Host "and 'Last month', 90 days and the comparisons on the Azure page fill in as they arrive."
}
if ($skipped.Count) {
    Write-Host "Not started: $($skipped -join ', '). Azure's reasons are above; run the script again to retry them." -ForegroundColor Yellow
}
