[CmdletBinding()]
param(
    [switch]$SkipMobile,
    [string]$PipIndexUrl = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Write-Step([string]$Text) { Write-Host "`n==> $Text" -ForegroundColor Cyan }

Write-Step "EXITY REMOTE AI — установка зависимостей"
Write-Host "Каталог проекта: $Root"

# --- Python ---------------------------------------------------------------
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Step "Создаю виртуальное окружение .venv"
    $base = $null
    foreach ($candidate in @("python", "python3", "py")) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) { $base = $cmd.Source; break }
    }
    if (-not $base) { throw "Python 3.11+ не найден в PATH. Установите Python с python.org и повторите." }
    & $base -m venv .venv
    if (-not (Test-Path $Python)) { throw "Не удалось создать .venv" }
}

Write-Step "Устанавливаю Python-зависимости (relay + agent)"
$pipArgs = @("-m", "pip", "install", "--prefer-binary", "--disable-pip-version-check")
if ($PipIndexUrl) { $pipArgs += @("-i", $PipIndexUrl, "--timeout", "30", "--retries", "3") }
$oldIndex = $env:PIP_INDEX_URL
if ($PipIndexUrl) { $env:PIP_INDEX_URL = $PipIndexUrl }
try {
    $bootstrapArgs = @("-m", "pip", "install", "--prefer-binary", "--disable-pip-version-check", "--upgrade", "pip", "setuptools", "wheel")
    if ($PipIndexUrl) { $bootstrapArgs += @("-i", $PipIndexUrl, "--timeout", "30", "--retries", "3") }
    & $Python @bootstrapArgs -q 2>$null
    if ($LASTEXITCODE -ne 0) { Write-Warning "Не удалось обновить pip/setuptools/wheel — пробую установить проект с текущими версиями." }
    & $Python @pipArgs --no-build-isolation -e "apps\relay" -e "apps\agent"
    if ($LASTEXITCODE -ne 0) { throw "pip install завершился с ошибкой (код $LASTEXITCODE)" }
} finally {
    $env:PIP_INDEX_URL = $oldIndex
}

# --- Mobile PWA -----------------------------------------------------------
if (-not $SkipMobile) {
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npm) { throw "Node.js/npm не найдены. Установите Node.js 20+ с nodejs.org и повторите (или запустите с -SkipMobile, если apps\mobile\dist уже собран)." }
    Write-Step "Собираю мобильное PWA (React + Vite)"
    Push-Location (Join-Path $Root "apps\mobile")
    try {
        if (Test-Path "package-lock.json") { & npm ci --no-audit --no-fund } else { & npm install --no-audit --no-fund }
        if ($LASTEXITCODE -ne 0) { throw "npm install завершился с ошибкой (код $LASTEXITCODE)" }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build завершился с ошибкой (код $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

# --- cloudflared (публичный доступ без VPS) -------------------------------
Write-Step "Готовлю публичный доступ (Cloudflare Quick Tunnel)"
try {
    & (Join-Path $PSScriptRoot "download-cloudflared.ps1")
    if ($LASTEXITCODE -ne 0) { Write-Warning "cloudflared не скачан — будет доступен только LAN-режим." }
} catch {
    Write-Warning "Не удалось подготовить cloudflared: $($_.Exception.Message). Будет доступен только LAN-режим."
}

Write-Step "Проверка"
& $Python -c "import fastapi, uvicorn, websockets, httpx, mss, PIL, cryptography, qrcode, pystray, cv2, dxcam; print('Python OK')"
if ($LASTEXITCODE -ne 0) { throw "Проверка Python-зависимостей не пройдена" }
$index = Join-Path $Root "apps\mobile\dist\index.html"
if (Test-Path $index) { Write-Host "PWA собрано: apps\mobile\dist" -ForegroundColor Green }
else { Write-Warning "apps\mobile\dist не найден — мобильное приложение не будет отдаваться relay. Запустите setup.ps1 без -SkipMobile." }
Write-Host "`nГотово. Постоянная служба (автозапуск, работает без терминала):" -ForegroundColor Green
Write-Host "  .\scripts\install-service.ps1 -Start" -ForegroundColor Green
Write-Host "Локальная панель:  .\scripts\open-panel.cmd" -ForegroundColor Green
