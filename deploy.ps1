# ============================================================
# Jewels Trading - Fast Deploy to Oracle Cloud
# Usage: powershell -ExecutionPolicy Bypass -File .\deploy.ps1
# ============================================================

$KEY     = "C:\Users\Ankita\Downloads\ssh-key-2026-11-17.key"
$REMOTE  = "ubuntu@161.33.160.34"
$LOCAL   = "C:\Users\Ankita\Documents\raj\trading"
$DEST    = "/home/ubuntu"

Write-Host ""
Write-Host "🚀 Jewels Fast Deploy" -ForegroundColor Cyan
Write-Host "========================" -ForegroundColor Cyan

Write-Host "📦 Syncing all project files..." -ForegroundColor Yellow

& scp -i "$KEY" -o StrictHostKeyChecking=no -r `
    "$LOCAL\ict_smc_system" `
    "$LOCAL\jewels" `
    "$LOCAL\tests" `
    "$LOCAL\server.py" `
    "$LOCAL\run_system.py" `
    "$LOCAL\run_xauusd_simulation.py" `
    "$LOCAL\xauusd_6m_simulation_trades.csv" `
    "${REMOTE}:${DEST}/"

if (Test-Path "$LOCAL\.env") {
    & scp -i "$KEY" -o StrictHostKeyChecking=no "$LOCAL\.env" "${REMOTE}:${DEST}/.env"
}

if ($LASTEXITCODE -ne 0) {
    Write-Host "❌ File transfer failed!" -ForegroundColor Red
    exit 1
}
Write-Host "✅ Files transferred successfully." -ForegroundColor Green

Write-Host "🔄 Restarting Jewels server (systemd)..." -ForegroundColor Yellow
& ssh -i "$KEY" -o StrictHostKeyChecking=no $REMOTE "pkill -f 'python3 server.py' 2>/dev/null; sleep 1; sudo systemctl restart jewels.service; sleep 3; sudo systemctl status jewels.service --no-pager | head -n 12"

Write-Host ""
Write-Host "🏥 Running health check..." -ForegroundColor Yellow
Start-Sleep -Seconds 2
$health = & ssh -i "$KEY" -o StrictHostKeyChecking=no $REMOTE "curl -s http://127.0.0.1:3000/api/health"
Write-Host "   $health" -ForegroundColor Green

Write-Host ""
Write-Host "🌐 Dashboard URL:" -ForegroundColor Cyan
Write-Host "   https://usc-essential-hammer-intranet.trycloudflare.com/jewels/index.html" -ForegroundColor White
Write-Host ""
