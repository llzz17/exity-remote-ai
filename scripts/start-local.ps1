[CmdletBinding()]
param(
    [int]$RelayPort = 8787,
    [int]$PanelPort = 8790,
    [string]$RelayHost = "0.0.0.0",
    [string]$PublicRelayUrl = "",
    [string]$RelayDataDir = "",
    [switch]$NoTray,
    [switch]$NoBrowser,
    [switch]$RelayOnly
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Не найдено .venv. Сначала запустите .\scripts\setup.ps1" }
$Index = Join-Path $Root "apps\mobile\dist\index.html"
if (-not (Test-Path $Index)) { throw "Не собрано мобильное PWA (apps\mobile\dist). Запустите .\scripts\setup.ps1" }

function Get-LanIPv4 {
    $addresses = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" }
    $preferred = $addresses | Where-Object { $_.InterfaceAlias -notmatch "Loopback|vEthernet|WSL|Hyper-V|Docker|Tailscale" } | Select-Object -First 1
    if (-not $preferred) { $preferred = $addresses | Select-Object -First 1 }
    if ($preferred) { return $preferred.IPAddress }
    return "127.0.0.1"
}

$LanIp = Get-LanIPv4
if (-not $PublicRelayUrl) { $PublicRelayUrl = "http://${LanIp}:$RelayPort" }
$PublicRelayUrl = $PublicRelayUrl.TrimEnd("/")
if ($RelayDataDir) { $RelayData = [System.IO.Path]::GetFullPath($RelayDataDir) } else { $RelayData = Join-Path $Root ".local-data\relay" }
New-Item -ItemType Directory -Force -Path $RelayData | Out-Null

$relayProcess = $null
$relayHealthy = $false
try {
    $healthUrl = "http://127.0.0.1:$RelayPort/api/health"
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2 -ErrorAction Stop
        if ($health.ok -eq $true) { $relayHealthy = $true }
    } catch { $relayHealthy = $false }

    if (-not $relayHealthy) {
        Write-Host "Запускаю relay на ${RelayHost}:$RelayPort (данные: $RelayData)" -ForegroundColor Cyan
        $env:EXITY_RELAY_DATA_DIR = $RelayData
        $env:EXITY_RELAY_STATIC_DIR = (Join-Path $Root "apps\mobile\dist")
        $env:EXITY_RELAY_HOST = $RelayHost
        $env:EXITY_RELAY_PORT = "$RelayPort"
        $relayLog = Join-Path $RelayData "relay.out.log"
        $relayErr = Join-Path $RelayData "relay.err.log"
        $relayProcess = Start-Process -FilePath $Python -ArgumentList @("-m", "exity_relay") -WorkingDirectory $Root `
            -WindowStyle Hidden -PassThru -RedirectStandardOutput $relayLog -RedirectStandardError $relayErr
        $deadline = (Get-Date).AddSeconds(25)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 400
            if ($relayProcess.HasExited) {
                $errText = if (Test-Path $relayErr) { Get-Content $relayErr -Tail 20 | Out-String } else { "" }
                throw "Relay завершился при запуске.`n$errText"
            }
            try {
                $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2 -ErrorAction Stop
                if ($health.ok -eq $true) { $relayHealthy = $true; break }
            } catch { }
        }
        if (-not $relayHealthy) { throw "Relay не ответил на $healthUrl за 25 секунд. Смотрите $relayErr" }
    } else {
        Write-Host "Relay уже запущен на порту $RelayPort — использую его." -ForegroundColor DarkGray
    }

    Write-Host ""
    Write-Host "  Адрес relay для телефона:            $PublicRelayUrl" -ForegroundColor Green
    Write-Host "  Локальная панель агента откроется в браузере на этом ПК (кнопка «Подготовить привязку телефона по QR-коду»)." -ForegroundColor Green
    if ($PublicRelayUrl -like "http://*") {
        Write-Host "  ВАЖНО: для установки на экран «Домой» и сканера QR нужен HTTPS (см. deploy\README.md). По HTTP приложение работает как вкладка браузера." -ForegroundColor Yellow
    }
    Write-Host ""

    if ($RelayOnly) {
        Write-Host "Relay запущен. Нажмите Ctrl+C для остановки." -ForegroundColor Cyan
        while ($true) { Start-Sleep -Seconds 1 }
    }

    $env:EXITY_RELAY_WS_URL = "ws://127.0.0.1:$RelayPort/ws"
    $env:EXITY_RELAY_HTTP_URL = "http://127.0.0.1:$RelayPort"
    $env:EXITY_PUBLIC_RELAY_URL = $PublicRelayUrl
    $env:EXITY_LOCAL_UI_PORT = "$PanelPort"
    $token = & $Python -c "from exity_agent.config import load_config; print(load_config().local_admin_token)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $token) {
        $panelUrl = "http://127.0.0.1:$PanelPort/?token=$(($token | Select-Object -Last 1).Trim())"
        Write-Host "  Локальная панель:                  $panelUrl" -ForegroundColor Green
        if (-not $NoBrowser) {
            try { Start-Process $panelUrl } catch { Write-Host "  Откройте локальную панель в браузере вручную: $panelUrl" -ForegroundColor Yellow }
        }
    }
    Write-Host ""
    $agentArgs = @("-m", "exity_agent")
    if ($NoTray) { $agentArgs += "--no-tray" }
    & $Python @agentArgs
} finally {
    if ($relayProcess -and -not $relayProcess.HasExited) {
        Write-Host "Останавливаю relay..." -ForegroundColor DarkGray
        try { Stop-Process -Id $relayProcess.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
}
