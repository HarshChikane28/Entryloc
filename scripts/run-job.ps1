<#
Entryloc: run one job with nobody in between (step 2 of the 2026-11-16 plan).

Ministral (in the GitHub Codespace, never on this laptop) works a Tally import sheet into the COPY company through
typed tools. Nothing reaches the real books until you approve and confirm with the two commands printed at the end.

Usage, from D:\ca-ai\repo in PowerShell:
  .\scripts\run-job.ps1 -File "D:\ca-ai\testdata\tally-samples\files\...\Bank Ledger with bank details.xlsx"
Options: -Tally "CA AI LAB" (the real books)  -Copy "CA_AI_Test" (the copy)  -KeepCodespace (don't stop it after)

Before: TallyPrime open with both companies loaded; laptop on the charger with the lid open.
#>
param(
    [Parameter(Mandatory = $true)][string]$File,
    [string]$Tally = "CA AI LAB",
    [string]$Copy = "CA_AI_Test",
    [string]$Codespace = "ca-ai-model-test-694rp7gr5grx2xq9q",
    [switch]$KeepCodespace
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$py = Join-Path (Get-Location) ".venv\Scripts\python.exe"
if (-not (Test-Path $File)) { throw "File not found: $File" }

Write-Host "1/5  Checking TallyPrime has '$Tally' and '$Copy' open..."
& $py -c "import sys; from ca_ai.tally import TallyClient; from ca_ai.bench.tally_lab import TallyLab; open_ = TallyLab(TallyClient('http://127.0.0.1:9000', timeout=20), sys.argv[1]).loaded_companies(); missing = [c for c in sys.argv[1:] if c not in open_]; print('   open:', ', '.join(open_) or 'none'); sys.exit(1 if missing else 0)" $Tally $Copy
if ($LASTEXITCODE -ne 0) { throw "Open both companies in TallyPrime first (F3: Select Company)." }

Write-Host "2/5  Starting the Codespace and Ministral (about 2 minutes)..."
gh codespace ssh -c $Codespace -- "pgrep -x ollama >/dev/null || (setsid nohup ollama serve > /tmp/ollama.log 2>&1 < /dev/null &); sleep 3; ollama pull ministral-3:8b > /tmp/pull.log 2>&1 && echo model-ready"
if ($LASTEXITCODE -ne 0) { throw "The Codespace or the model didn't start." }

Write-Host "3/5  Opening the tunnel to Ministral..."
$tunnel = Start-Job -ScriptBlock {
    param($cs)
    while ($true) {
        gh codespace ssh -c $cs -- -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -L 11434:127.0.0.1:11434 "while true; do sleep 60; done"
        Start-Sleep 10
    }
} -ArgumentList $Codespace
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 3 | Out-Null; $ready = $true; break } catch { Start-Sleep 2 }
}
try {
    if (-not $ready) { throw "The tunnel didn't open." }
    Write-Host "4/5  Ministral is working the file into '$Copy'. This takes minutes; each entry is shown as it goes."
    & $py -m ca_ai job run --tally $Tally --copy $Copy --file $File
    $jobExit = $LASTEXITCODE
}
finally {
    Write-Host "5/5  Closing the tunnel$(if (-not $KeepCodespace) { ' and stopping the Codespace' })..."
    Stop-Job $tunnel -ErrorAction SilentlyContinue; Remove-Job $tunnel -Force -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name = 'ssh.exe' or Name = 'gh.exe'" |
        Where-Object { $_.CommandLine -match "11434" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    if (-not $KeepCodespace) { gh codespace stop -c $Codespace | Out-Null }
}
exit $jobExit
