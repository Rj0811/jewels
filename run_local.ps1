param(
    [ValidateSet("benchmark","replay")][string]$Mode = "benchmark",
    [ValidateSet("baseline","macro","qml")][string]$Profile = "macro",
    [int]$Bars = 0
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$root = $PSScriptRoot
$logDir = Join-Path $root "local-logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("run-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")
Start-Transcript -Path $log
function Invoke-Checked {
    param([string]$Exe,[string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed with exit code $LASTEXITCODE" }
}
function Ensure-Checkout {
    param([string]$Folder,[string]$Commit)
    if (!(Test-Path $Folder)) {
        Invoke-Checked git @("worktree","add","--detach",$Folder,$Commit)
    }
    $actual = & git -C $Folder rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -ne $Commit) { throw "Unexpected checkout in $Folder; move it aside before retrying." }
}
try {
    Invoke-Checked git @("fetch","origin")
    Ensure-Checkout "model" "1d6c964668a7116dd0798f95f1463430e932d4b2"
    Ensure-Checkout "historical-source" "c2e667b2a5e603b24b0c20bfdd7c1c75b5d76eb6"
    Ensure-Checkout "reference" "4e5712b7757981e92baf4bafb1a4fc8d63d6f6d7"
    if (!(Test-Path ".venv/Scripts/python.exe")) { Invoke-Checked python @("-m","venv",".venv") }
    $py = Join-Path $root ".venv/Scripts/python.exe"
    Invoke-Checked $py @("-m","pip","install","numpy","pandas")
    foreach ($tf in @("1m","5m")) {
        New-Item -ItemType Directory -Force "model/data/xauusd/tickerlayer/$tf" | Out-Null
        $existing = Get-ChildItem "model/data/xauusd/tickerlayer/$tf" -Filter "*.csv" | Where-Object Name -ne "merged.csv"
        if ($existing) { throw "Unexpected CSV files in model dataset folder; move them aside to avoid duplicate data." }
    }
    New-Item -ItemType Directory -Force "model/scripts" | Out-Null
    Invoke-Checked $py @("scripts/prepare_local_data.py")
    Copy-Item scripts/causal_strategy.py model/ict_smc_system/strategy.py -Force
    Copy-Item scripts/causal_patterns.py model/ict_smc_system/patterns.py -Force
    Copy-Item reference/scripts/causal_patterns.py model/scripts/reference_patterns.py -Force
    Copy-Item reference/scripts/causal_strategy.py model/scripts/reference_strategy.py -Force
    foreach ($file in @("benchmark_engine.py","compare_mtf_baseline.py","conservative_execution.py","test_conservative_execution.py","structural_stops.py","liquidity_displacement.py")) {
        Copy-Item "scripts/$file" "model/scripts/$file" -Force
    }
    $env:PYTHONUNBUFFERED = "1"
    $env:PROFILE = $Profile
    Set-Location model
    Invoke-Checked $py @("scripts/test_conservative_execution.py")
    if ($Mode -eq "benchmark") {
        Invoke-Checked $py @("-u","scripts/benchmark_engine.py")
    } else {
        Invoke-Checked $py @("-u","scripts/compare_mtf_baseline.py","--clock","closed","--bars","$Bars")
    }
    Write-Host "Completed successfully. Reports: model/comparison*"
} catch {
    Write-Host "FAILED: $_" -ForegroundColor Red
    throw
} finally {
    Set-Location $root
    Write-Host "Log: $log"
    Stop-Transcript
}
