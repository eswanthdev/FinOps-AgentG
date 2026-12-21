<#
.SYNOPSIS
  Releases the Azure workspace of CostLens with your default AWS CLI profile, in us-east-1.

.DESCRIPTION
  Run it in PowerShell from your FinOps-AgentG folder (any branch checked out), with feature-azure.bundle in that folder.
  It asks once before changing anything, then:
    1. checks that the release contains everything on GitHub's feature/visualize-live-dashboards (your colleague's branch) and
       feature/azure, then pushes only the branch feature/azure (the image build clones from there); no other branch is touched
    2. checks that the secret costlens/azure-reader exists
    3. updates the costlens-lake stack (adds the Azure bucket and the azure_cost table)
    4. builds the image from the commit and waits for the build
    5. updates the costlens stack: new ImageTag and the Azure settings (this releases the live site)
    6. runs the jobs function once, which copies the Azure export into the lake
  It stops at the first failure and says which step failed. It deletes nothing.
#>
[CmdletBinding()]
param(
    [string]$Commit = "",  # empty: the newest commit of feature/azure from the bundle
    [string]$Profile = "default",
    [string]$AzurePrefix = "costlensstrg/CUR-costlens"
)

$ErrorActionPreference = "Stop"
$Region = "us-east-1"

function Run {
    # Run a command-line tool and stop on failure; its own error text is shown.
    param([string]$What, [scriptblock]$Block)
    $ErrorActionPreference = "Continue"
    $output = & $Block
    if ($LASTEXITCODE -ne 0) { throw "$What failed (see the message above)." }
    return $output
}

function Step($n, $text) { Write-Host ""; Write-Host "[$n/6] $text" -ForegroundColor Cyan }

foreach ($tool in "git", "aws") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed or not on PATH." }
}
if (-not (Test-Path ".git")) { throw "Run this from the FinOps-AgentG folder (the one that holds .git)." }

$who = Run "Checking the AWS profile" { aws sts get-caller-identity --profile $Profile --region $Region --query Arn --output text }
Write-Host "AWS profile '$Profile': $who"
Write-Host ""
Write-Host "This will push feature/azure, update the stacks costlens-lake and costlens in $Region, build the image of feature/azure and release it." -ForegroundColor Yellow
if ((Read-Host "Go ahead? (Y/N)") -notmatch '^[Yy]') { Write-Host "Nothing was changed."; return }

# ------------------------------------------------------------------ 1. branch
Step 1 "Pushing feature/azure to GitHub"
Run "Fetching GitHub" { git fetch origin } | Out-Null  # the bundle builds on what is already on GitHub
if (Test-Path "feature-azure.bundle") {
    # Only moves feature/azure forward; never overwrites a commit made on this computer.
    $here = (Run "Reading the current branch" { git rev-parse --abbrev-ref HEAD }).Trim()
    if ($here -eq "feature/azure") { Run "Updating the branch from the bundle" { git pull --ff-only .\feature-azure.bundle feature/azure } | Out-Null }
    else { Run "Updating the branch from the bundle" { git fetch .\feature-azure.bundle "feature/azure:feature/azure" } | Out-Null }
} else {
    $ErrorActionPreference = "Continue"
    & git rev-parse --verify --quiet "refs/heads/feature/azure" | Out-Null
    $hasBranch = $LASTEXITCODE -eq 0
    $ErrorActionPreference = "Stop"
    if (-not $hasBranch) { throw "feature-azure.bundle is not in this folder. Download it from the chat into this folder." }
}
$head = (Run "Reading the branch" { git rev-parse "refs/heads/feature/azure" }).Trim()
if (-not $Commit) { $Commit = $head }
if ($head -ne $Commit) { throw "feature/azure is at $head, not $Commit. Tell Claude." }
$Tag = $Commit.Substring(0, 7)
Write-Host "  Releasing commit $Tag."
# A colleague works on feature/visualize-live-dashboards. A release must contain all of it, and all of feature/azure on GitHub,
# or it would take their work off the site. Claude merges them before each bundle; this only checks, before anything is changed.
foreach ($branch in "feature/visualize-live-dashboards", "feature/azure") {
    $ErrorActionPreference = "Continue"
    & git merge-base --is-ancestor "refs/remotes/origin/$branch" $Commit 2>$null
    $contained = $LASTEXITCODE -eq 0
    $ErrorActionPreference = "Stop"
    if (-not $contained) {
        Write-Host ""
        Write-Host "  $branch on GitHub has work that $Tag does not contain:" -ForegroundColor Yellow
        & git log --oneline "$Commit..refs/remotes/origin/$branch" | Select-Object -First 10 | ForEach-Object { Write-Host "    $_" }
        throw "Stopped before pushing; nothing was changed. Tell Claude in the chat, so it merges $branch first."
    }
}
Write-Host "  It contains everything on feature/visualize-live-dashboards and feature/azure."
# Only this one branch is pushed, by its full name. No other branch is pushed or changed.
# The templates are read from the commit itself, so the branch you have checked out does not matter and is not changed.
$work = Join-Path $env:TEMP "costlens-release"
New-Item -ItemType Directory -Force -Path $work | Out-Null
$LakeTemplate = Join-Path $work "costlens-lake.yaml"
$AppTemplate = Join-Path $work "costlens-app.yaml"
foreach ($pair in @(@("infrastructure/us-east-1/costlens-lake.yaml", $LakeTemplate), @("infrastructure/us-east-1/costlens-app.yaml", $AppTemplate))) {
    $text = (Run "Reading $($pair[0]) from $Tag" { git show "$($Commit):$($pair[0])" }) -join "`n"
    [System.IO.File]::WriteAllText($pair[1], $text + "`n")
}
Run "Pushing the branch" { git push origin "refs/heads/feature/azure:refs/heads/feature/azure" } | Out-Null
Write-Host "  Pushed feature/azure only."

# ------------------------------------------------------------------ 2. secret
Step 2 "Checking the secret costlens/azure-reader"
$ErrorActionPreference = "Continue"
$secret = & aws secretsmanager describe-secret --secret-id "costlens/azure-reader" --profile $Profile --region $Region --query Name --output text 2>$null
$found = $LASTEXITCODE -eq 0
$ErrorActionPreference = "Stop"
if (-not $found) {
    throw "The secret costlens/azure-reader does not exist. Run setup-costlens-azure.ps1 again, answer N to steps 1-3 and Y to steps 4 and 5, then run this script again."
}
Write-Host "  Found $secret."

# ------------------------------------------------------------------ 3. lake
Step 3 "Updating the costlens-lake stack (Azure bucket and table)"
Run "Updating costlens-lake" { aws cloudformation deploy --stack-name costlens-lake --template-file $LakeTemplate `
    --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --profile $Profile --region $Region }

# ------------------------------------------------------------------ 4. image
Step 4 "Building image $Tag (takes a few minutes)"
$build = (Run "Starting the build" { aws codebuild start-build --project-name costlens-image --profile $Profile --region $Region `
    --environment-variables-override "name=COMMIT,value=$Commit,type=PLAINTEXT" --query build.id --output text }).Trim()
do {
    Start-Sleep -Seconds 20
    $status = (Run "Reading the build status" { aws codebuild batch-get-builds --ids $build --profile $Profile --region $Region --query "builds[0].buildStatus" --output text }).Trim()
    Write-Host "  $status"
} while ($status -eq "IN_PROGRESS")
if ($status -ne "SUCCEEDED") { throw "The image build ended with $status. Its log is in CodeBuild, build $build." }

# ------------------------------------------------------------------ 5. release
Step 5 "Releasing $Tag with Azure turned on (costlens stack)"
$previous = (Run "Reading the live version" { aws cloudformation describe-stacks --stack-name costlens --profile $Profile --region $Region `
    --query "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue" --output text }).Trim()
Write-Host "  The live site runs $previous now. To go back later:"
Write-Host "  aws cloudformation deploy --stack-name costlens --template-file $AppTemplate --capabilities CAPABILITY_IAM --profile $Profile --region $Region --parameter-overrides ImageTag=$previous AzureStorageAccount=" -ForegroundColor DarkGray
Run "Updating costlens" { aws cloudformation deploy --stack-name costlens --template-file $AppTemplate `
    --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --profile $Profile --region $Region `
    --parameter-overrides "ImageTag=$Tag" "AzureStorageAccount=costlensstrg" "AzureContainer=costlensstrg" "AzurePrefix=$AzurePrefix" "AzureSecretName=costlens/azure-reader" }

# ------------------------------------------------------------------ 6. first copy
Step 6 "Copying the Azure export into the lake now"
$jobs = (Run "Finding the jobs function" { aws cloudformation describe-stack-resource --stack-name costlens --logical-resource-id Jobs `
    --profile $Profile --region $Region --query StackResourceDetail.PhysicalResourceId --output text }).Trim()
$payload = Join-Path $env:TEMP "costlens-jobs.json"
$result = Join-Path $env:TEMP "costlens-jobs-out.json"
[System.IO.File]::WriteAllText($payload, '{"job": "hourly"}')
Run "Running the jobs function" { aws lambda invoke --function-name $jobs --payload "fileb://$payload" --cli-read-timeout 900 `
    --profile $Profile --region $Region $result } | Out-Null
$out = Get-Content $result -Raw
Write-Host $out
Write-Host ""
if ($out -match '"azure"\s*:\s*"') {
    Write-Host "The Azure copy failed. Send Claude the line above that starts with ""azure""." -ForegroundColor Yellow
} else {
    Write-Host "Done. Open CostLens and switch to Azure." -ForegroundColor Green
}
