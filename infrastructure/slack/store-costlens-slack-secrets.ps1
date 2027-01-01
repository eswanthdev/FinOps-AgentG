<#
.SYNOPSIS
  Stores the CostLens Slack app's two secrets in AWS Secrets Manager ("Ask in Slack").

.DESCRIPTION
  Run this on your own computer, in PowerShell, with the AWS CLI installed and your AWS profile signed in.
  Do this after you created the Slack app from the CostLens manifest and installed it to your workspace.

  It asks for two values from the app's pages at https://api.slack.com/apps :
    - Signing Secret     (Basic Information, App Credentials)
    - Bot User OAuth Token, starting with xoxb-   (OAuth & Permissions)
  What you type is hidden. Each value goes straight into its own secret in AWS Secrets Manager (us-east-1):
    costlens/slack-signing   the web function reads it to check that a request is from Slack
    costlens/slack-bot       only the chat function reads it, to reply as the bot
  Nothing is printed, and nothing is written to disk outside a temporary file that is removed straight after use.
  Two secrets cost about 0.80 USD a month.

  It also asks Slack which workspace the token belongs to, and prints the workspace id. Afterwards, give Claude the
  two ids it prints (neither is a secret). CostLens then switches Slack on.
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

function Ask-Hidden($prompt) {
    $secure = Read-Host $prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
}

function Store-Secret($name, $json, $profile, $what) {
    $file = New-TemporaryFile
    try {
        [System.IO.File]::WriteAllText($file, $json, [System.Text.UTF8Encoding]::new($false))
        $ErrorActionPreference = "Continue"
        & aws secretsmanager describe-secret --secret-id $name --region us-east-1 --profile $profile --output text --query ARN 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            & aws secretsmanager put-secret-value --secret-id $name --region us-east-1 --profile $profile --secret-string "file://$file" --output text --query ARN | Out-Null
        } else {
            & aws secretsmanager create-secret --name $name --region us-east-1 --profile $profile --description $what --secret-string "file://$file" --output text --query ARN | Out-Null
        }
        $exit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($exit -ne 0) { throw "Storing $name in AWS failed (see the message above)." }
    } finally { Remove-Item $file -Force -ErrorAction SilentlyContinue }
    Write-Host "  Stored $name."
}

if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
    throw "The AWS CLI is not installed. Install it from https://aws.amazon.com/cli/ and open a new PowerShell window."
}

Write-Host "CostLens: store the Slack app's secrets in AWS" -ForegroundColor Green
Write-Host ""
$AppId      = Ask "App ID of the CostLens Slack app (Basic Information; starts with A)" ""
$AwsProfile = Ask "AWS CLI profile" "default"
if ($AppId -notmatch '^A[A-Z0-9]{6,20}$') { throw "The App ID starts with A and has only capital letters and digits, like A0123ABCDEF." }

$signing = Ask-Hidden "Signing Secret (hidden)"
if ($signing -notmatch '^[0-9a-f]{32}$') { throw "That does not look like a signing secret (32 characters, 0-9 and a-f). Nothing was stored." }
$token = Ask-Hidden "Bot User OAuth Token, starting with xoxb- (hidden)"
if ($token -notmatch '^xoxb-[A-Za-z0-9-]{20,200}$') { throw "That does not look like a bot token (it starts with xoxb-). Nothing was stored." }

Write-Host ""
Write-Host "Asking Slack which workspace this token belongs to..."
$who = Invoke-RestMethod -Method Post -Uri "https://slack.com/api/auth.test" -Headers @{ Authorization = "Bearer $token" }
if (-not $who.ok) { throw "Slack did not accept the token ($($who.error)). Nothing was stored." }
Write-Host "  Workspace '$($who.team)', bot user '$($who.user)'."

$answer = Read-Host "Store both secrets in AWS Secrets Manager, us-east-1, profile '$AwsProfile'? (Y/N)"
if ($answer -notmatch '^[Yy]') { Write-Host "Nothing was stored."; return }

Store-Secret "costlens/slack-signing" (@{ signing_secret = $signing } | ConvertTo-Json -Compress) $AwsProfile "CostLens Slack app: signing secret"
Store-Secret "costlens/slack-bot"     (@{ bot_token = $token } | ConvertTo-Json -Compress)        $AwsProfile "CostLens Slack app: bot token"
$signing = $null; $token = $null

Write-Host ""
Write-Host "Done. Send these values to Claude (neither is a secret):" -ForegroundColor Green
[ordered]@{ slack_team_id = $who.team_id; slack_app_id = $AppId } | Format-List
