param([switch]$Smoke)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force juls-results | Out-Null
$log = "juls-results/local-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log"
try {
    if (!(Test-Path ".venv-juls/Scripts/python.exe")) {
        python -m venv .venv-juls
        if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed" }
    }
    $py = ".venv-juls/Scripts/python.exe"
    & $py -m pip install "numpy<3" "pandas<3"
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
    $argsList = @("-u","run_juls.py")
    if ($Smoke) { $argsList += "--smoke" }
    & $py @argsList 2>&1 | Tee-Object -FilePath $log
    if ($LASTEXITCODE -ne 0) { throw "Replay failed; see $log" }
    Write-Host "Results: juls-results"
} catch {
    $_ | Out-String | Tee-Object -FilePath $log -Append
    exit 1
}
