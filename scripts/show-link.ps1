[CmdletBinding()]
param(
    [switch]$NoCopy
)

# Показывает публичную ссылку на этот компьютер и копирует её в буфер обмена.
# Это ссылка «на сайт этого ПК» без секрета привязки: она открывает уже
# привязанный к компьютеру браузер (Safari на iPhone или Chrome на Android).
# Для нового устройства используйте QR-код в локальной панели (ссылка с #pair=…).

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$cfgPath = Join-Path $Root ".local-data\agent\config.json"
if (-not (Test-Path $cfgPath)) {
    Write-Host "Конфигурация агента не найдена. Запустите службу: .\scripts\install-service.ps1 -Start" -ForegroundColor Yellow
    exit 1
}
$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$port = $cfg.local_ui_port
$stateUrl = "http://127.0.0.1:${port}/api/state"
try {
    $state = Invoke-RestMethod -Uri $stateUrl -Headers @{ "X-Exity-Token" = $cfg.local_admin_token } -TimeoutSec 3 -ErrorAction Stop
} catch {
    Write-Host "Агент не отвечает на 127.0.0.1:${port}. Проверьте службу: .\scripts\install-service.ps1 -Status" -ForegroundColor Yellow
    exit 1
}

$url = [string]$state.publicUrl
$tunnelState = if ($state.tunnel) { [string]$state.tunnel.state } else { "disabled" }
Write-Host ""
Write-Host "Публичная ссылка на этот компьютер:" -ForegroundColor Cyan
Write-Host "  $url" -ForegroundColor Green
if ($tunnelState -eq "running") {
    Write-Host "Туннель Cloudflare: активен. Эта ссылка работает из любой сети (HTTPS)." -ForegroundColor DarkGray
} elseif ($tunnelState -eq "disabled") {
    Write-Host "Туннель выключен: это LAN-адрес, он работает только в той же Wi-Fi сети." -ForegroundColor Yellow
} else {
    $detail = if ($state.tunnel -and $state.tunnel.error) { ": " + $state.tunnel.error } else { "" }
    Write-Host "Туннель сейчас не активен ($tunnelState$detail). Показан запасной LAN-адрес." -ForegroundColor Yellow
}
Write-Host "Ссылка без #pair=… открывает уже привязанный браузер. Для нового устройства отсканируйте QR в панели." -ForegroundColor DarkGray
if (-not $NoCopy) {
    try {
        Set-Clipboard -Value $url
        Write-Host "Ссылка скопирована в буфер обмена." -ForegroundColor Green
    } catch {
        Write-Host "Не удалось скопировать автоматически — выделите ссылку выше вручную." -ForegroundColor Yellow
    }
}
