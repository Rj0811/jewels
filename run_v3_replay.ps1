param(
    [ValidateSet("2026-07","2026-08","2026-09","2026-10","2026-11","all")][string]$Month = "2026-11",
    [int]$Port = 8765,
    [switch]$SkipGenerate
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Root = "research/jewel_five/v3_replay"
$Python = (Get-Command python -ErrorAction Stop).Source
$Months = if ($Month -eq "all") { @("2026-07","2026-08","2026-09","2026-10","2026-11") } else { @($Month) }
$OpenMonth = if ($Month -eq "all") { "2026-11" } else { $Month }
if (-not $SkipGenerate) {
    & $Python -m pip install numpy pandas
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    foreach ($M in $Months) {
        $Data = "data/binance-v3/$M"
        & $Python "research/jewel_five/v21_review/download_inputs.py" --out $Data --month $M
        if ($LASTEXITCODE -ne 0) { throw "Binance download failed: $M" }
        & $Python "$Root/run.py" --data $Data --month $M --out "$Root/results"
        if ($LASTEXITCODE -ne 0) { throw "Replay export failed: $M" }
    }
}
if (-not (Test-Path "$Root/results/$OpenMonth.json")) { throw "Replay bundle missing. Run without -SkipGenerate." }
$URL = "http://127.0.0.1:$Port/dashboard/index.html?data=../results/$OpenMonth.json"
$Server = Start-Process -FilePath $Python -ArgumentList @("-m","http.server","$Port","--bind","127.0.0.1","--directory",$Root) -PassThru -NoNewWindow
try {
    $Ready = $false
    for ($i=0; $i -lt 20; $i++) {
        if ($Server.HasExited) { throw "Replay server failed (port may be in use)." }
        try { Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/dashboard/index.html" -TimeoutSec 1 | Out-Null; $Ready = $true; break } catch { Start-Sleep -Milliseconds 250 }
    }
    if (-not $Ready) { throw "Local replay server did not become ready." }
    Start-Process $URL
    Write-Host "Replay Lab: $URL"
    Write-Host "Press Ctrl+C to close the replay server."
    Wait-Process -Id $Server.Id
} finally { if (-not $Server.HasExited) { Stop-Process -Id $Server.Id } }
