<#
Entryloc: QuickBooks sandbox start step (2026-11-19).

Usage, from D:\ca-ai\repo in PowerShell 7:
  .\scripts\qb-setup.ps1             first time: asks for the app keys once (the secret is hidden), saves them for
                                     your Windows account only, connects the sandbox company if needed, then checks
  .\scripts\qb-setup.ps1 -NewKeys    replace the saved keys (e.g. after regenerating the secret)
  .\scripts\qb-setup.ps1 -SkipPost   check only; don't post the test entry

The keys file lives in %USERPROFILE%\.entryloc, never in the repo. Entryloc's tokens are kept there too.
Before: http://localhost:8766/quickbooks/callback saved under your app's Settings > Redirect URIs (Development).
#>
param([switch]$NewKeys, [switch]$SkipPost, [string]$By = "Harsh")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$py = Join-Path (Get-Location) ".venv\Scripts\python.exe"
$dir = Join-Path $env:USERPROFILE ".entryloc"
$file = Join-Path $dir "quickbooks-app.json"
$redirect = "http://localhost:8766/quickbooks/callback"

# From now on the saved keys are used. Keys typed into this window earlier would override them, so clear those.
Remove-Item Env:ENTRYLOC_QB_CLIENT_ID, Env:ENTRYLOC_QB_CLIENT_SECRET, Env:ENTRYLOC_QB_REDIRECT_URI,
    Env:ENTRYLOC_QB_ENVIRONMENT -ErrorAction SilentlyContinue

if ($NewKeys -or -not (Test-Path $file)) {
    Write-Host "QuickBooks app keys: developer.intuit.com > your app > Keys and credentials > Development."
    $id = (Read-Host "Client ID").Trim()
    $hidden = Read-Host "Client secret (hidden)" -AsSecureString   # works in Windows PowerShell 5.1 and PowerShell 7
    $secret = (New-Object System.Net.NetworkCredential("", $hidden)).Password.Trim()
    if (-not $id -or -not $secret) { throw "Both the client ID and the client secret are needed." }
    New-Item -ItemType Directory -Force $dir | Out-Null
    $json = [ordered]@{ client_id = $id; client_secret = $secret; environment = "sandbox"; redirect_uri = $redirect } |
        ConvertTo-Json
    [System.IO.File]::WriteAllText($file, $json, (New-Object System.Text.UTF8Encoding($false)))   # UTF-8, no BOM
    $secret = $null
    icacls $file /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null   # readable by your Windows account only
    Write-Host "Saved to $file (your Windows account only; never in the repo).`n"
}

Write-Host "1/3  Connection"
$status = & $py -m ca_ai qb status
if ($LASTEXITCODE -ne 0) { $status | ForEach-Object { Write-Host "   $_" }; throw "Checking the connection failed." }
$status | ForEach-Object { Write-Host "   $_" }
if (($status -join "`n") -match "Nothing connected|connection 0 days") {
    Write-Host "   Not connected: opening Intuit's sign-in page. Sign in, pick the sandbox company, click Connect."
    & $py -m ca_ai qb connect
    if ($LASTEXITCODE -ne 0) { throw "Connecting failed. Is $redirect saved under your app's Settings > Redirect URIs?" }
}

Write-Host "`n2/3  Chart of accounts"
$accounts = & $py -m ca_ai qb accounts
if ($LASTEXITCODE -ne 0) { $accounts | ForEach-Object { Write-Host "   $_" }; throw "Reading the accounts failed." }
Write-Host "   $(@($accounts).Count) accounts read from QuickBooks."

if ($SkipPost) { Write-Host "`n3/3  Test entry skipped (-SkipPost)."; exit 0 }
Write-Host "`n3/3  One test entry (100.00, sandbox), then read back"
& $py -m ca_ai qb post-test --by $By
if ($LASTEXITCODE -ne 0) { throw "The test entry didn't pass." }
Write-Host "`nQuickBooks sandbox: ready."
