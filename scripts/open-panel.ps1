[CmdletBinding()]
param(
    [switch]$PrintOnly
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Не найдено .venv. Сначала запустите .\scripts\setup.ps1" }
Set-Location $Root

# Ищем данные агента: явный env → .local-data\agent (служба/эта копия) → %APPDATA%
$candidates = @()
if ($env:EXITY_AGENT_DATA_DIR) { $candidates += $env:EXITY_AGENT_DATA_DIR }
$candidates += (Join-Path $Root ".local-data\agent")
if ($env:APPDATA) { $candidates += (Join-Path $env:APPDATA "ExityRemoteAI") }
$dataDir = $null
foreach ($c in $candidates) { if (Test-Path (Join-Path $c "config.json")) { $dataDir = $c; break } }
if (-not $dataDir) {
    throw "Конфигурация агента не найдена. Запустите .\scripts\start-local.ps1 (или .\scripts\install-agent.ps1 -StartNow)."
}

$info = & $Python -c "import json,sys; c=json.load(open(sys.argv[1],encoding='utf-8')); print(c['local_ui_port']); print(c['local_admin_token'])" (Join-Path $dataDir "config.json")
if ($LASTEXITCODE -ne 0 -or -not $info) { throw "Не удалось прочитать конфигурацию агента: $dataDir" }
$port = ($info[0]).Trim()
$token = ($info[1]).Trim()
$url = "http://127.0.0.1:$port/?token=$token"

$alive = $false
try {
    $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
    if ($r.StatusCode -eq 200 -and $r.Content -match "Подготовить привязку телефона") { $alive = $true }
} catch { $alive = $false }

if (-not $alive) {
    Write-Host "Агент не отвечает на http://127.0.0.1:$port." -ForegroundColor Yellow
    Write-Host "Запустите службу:  .\scripts\install-service.ps1 -Start   (или перезагрузите ПК — она стартует сама)" -ForegroundColor Yellow
    Write-Host "Проверить состояние: .\scripts\install-service.ps1 -Status" -ForegroundColor Yellow
    exit 1
}
Write-Host "Локальная панель агента: http://127.0.0.1:$port/ (токен подставлен в ссылку)" -ForegroundColor Green
if ($PrintOnly) { Write-Output $url; exit 0 }
Start-Process $url
Write-Host "Панель открыта в браузере. Нажмите на ней «Подготовить привязку телефона по QR-коду»." -ForegroundColor Green
