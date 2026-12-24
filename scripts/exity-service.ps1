[CmdletBinding()]
param()

# Постоянный фоновый супервизор EXITY REMOTE AI.
# Запускается планировщиком Windows (ExityRemoteAI) при входе в систему скрыто и
# с правами администратора. Сам поднимает локальный relay и агента, следит за их
# здоровьем и перезапускает при падении. Не зависит от терминала/DSH/ассистента.

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$DataRoot = Join-Path $Root ".local-data"
$AgentData = Join-Path $DataRoot "agent"
$RelayData = Join-Path $DataRoot "relay"
$Logs = Join-Path $DataRoot "logs"
New-Item -ItemType Directory -Force -Path $Logs, $AgentData, $RelayData | Out-Null
$LogFile = Join-Path $Logs "service.log"

function Write-ServiceLog([string]$Message) {
    $line = "{0} {1}" -f (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $Message
    try { Add-Content -Path $LogFile -Value $line -Encoding UTF8 } catch { }
}

$mutex = New-Object System.Threading.Mutex($false, "Global\ExityRemoteAI_Supervisor")
$hasMutex = $false
try { $hasMutex = $mutex.WaitOne(0) } catch { $hasMutex = $false }
if (-not $hasMutex) {
    Write-ServiceLog "Супервизор уже запущен — выхожу."
    exit 0
}

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-ServiceLog "ОШИБКА: не найден .venv\Scripts\python.exe — запустите scripts\setup.ps1"
    exit 1
}

# На этой машине .venv\Scripts\python.exe — лаунчер, который может понижать
# уровень целостности. Для агента (управление вводом поверх привилегированных
# окон) запускаем базовый python напрямую; relay может работать и через venv.
$AgentPython = $VenvPython
$venvCfg = Join-Path $Root ".venv\pyvenv.cfg"
if (Test-Path $venvCfg) {
    $homeLine = Get-Content $venvCfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
    if ($homeLine) {
        $homeDir = ($homeLine -replace '^\s*home\s*=\s*', '').Trim()
        $candidate = Join-Path $homeDir "python.exe"
        if (Test-Path $candidate) { $AgentPython = $candidate }
    }
}

$RelayPort = 8787
$PanelPort = 8790
$RelayHealthUrl = "http://127.0.0.1:$RelayPort/api/health"
$PanelUrl = "http://127.0.0.1:$PanelPort/"
$PythonPathValue = (Join-Path $Root "apps\agent") + ";" + (Join-Path $Root "apps\relay") + ";" + (Join-Path $Root ".venv\Lib\site-packages")

function Test-RelayHealth {
    try {
        $r = Invoke-RestMethod -Uri $RelayHealthUrl -TimeoutSec 2 -ErrorAction Stop
        return [bool]$r.ok
    } catch { return $false }
}

function Test-AgentHealth {
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:$PanelPort/api/health" -TimeoutSec 2 -ErrorAction Stop
        return [bool]$r.ok
    } catch { return $false }
}

function Start-RelayProcess {
    $env:PYTHONPATH = $PythonPathValue
    $env:EXITY_RELAY_DATA_DIR = $RelayData
    $env:EXITY_RELAY_STATIC_DIR = (Join-Path $Root "apps\mobile\dist")
    $env:EXITY_RELAY_HOST = "0.0.0.0"
    $env:EXITY_RELAY_PORT = "$RelayPort"
    Remove-Item Env:EXITY_AGENT_DATA_DIR, Env:EXITY_RELAY_WS_URL, Env:EXITY_RELAY_HTTP_URL, Env:EXITY_PUBLIC_RELAY_URL, Env:EXITY_TUNNEL_ENABLED, Env:EXITY_LOCAL_UI_PORT, Env:EXITY_CLOUDFLARED_PATH -ErrorAction SilentlyContinue
    $p = Start-Process -FilePath $VenvPython -ArgumentList @("-m", "exity_relay") -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $Logs "relay.out.log") -RedirectStandardError (Join-Path $Logs "relay.err.log")
    Write-ServiceLog "Запущен relay (PID $($p.Id))"
    return $p
}

function Start-AgentProcess {
    $env:PYTHONPATH = $PythonPathValue
    Remove-Item Env:EXITY_RELAY_DATA_DIR, Env:EXITY_RELAY_STATIC_DIR, Env:EXITY_RELAY_HOST, Env:EXITY_RELAY_PORT -ErrorAction SilentlyContinue
    $env:EXITY_AGENT_DATA_DIR = $AgentData
    $env:EXITY_RELAY_WS_URL = "ws://127.0.0.1:$RelayPort/ws"
    $env:EXITY_RELAY_HTTP_URL = "http://127.0.0.1:$RelayPort"
    $env:EXITY_LOCAL_UI_PORT = "$PanelPort"
    Remove-Item Env:EXITY_PUBLIC_RELAY_URL, Env:EXITY_TUNNEL_ENABLED, Env:EXITY_CLOUDFLARED_PATH -ErrorAction SilentlyContinue
    $p = Start-Process -FilePath $AgentPython -ArgumentList @("-m", "exity_agent", "--no-tray") -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $Logs "agent.out.log") -RedirectStandardError (Join-Path $Logs "agent.err.log")
    Write-ServiceLog "Запущен агент (PID $($p.Id))"
    return $p
}

function Stop-OrphanCloudflared {
    # Если агент упал/был убит, его дочерний cloudflared может остаться сиротой.
    # Перед запуском нового агента убираем такие процессы, чтобы не копились туннели.
    $procs = Get-CimInstance Win32_Process -Filter "Name='cloudflared.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -match '--url\s+http://127\.0\.0\.1:8787'
    }
    foreach ($p in $procs) {
        try { & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null } catch { }
    }
    return @($procs).Count
}

Write-ServiceLog "Супервизор EXITY запущен (PID $PID, пользователь $env:USERDOMAIN\$env:USERNAME)"
$script:RelayProc = $null
$script:AgentProc = $null
try {
    while ($true) {
        if (-not (Test-RelayHealth)) {
            if ($script:RelayProc -and -not $script:RelayProc.HasExited) {
                try { & taskkill /PID $script:RelayProc.Id /T /F 2>$null | Out-Null } catch { }
                Start-Sleep -Milliseconds 500
            }
            $script:RelayProc = Start-RelayProcess
            $deadline = (Get-Date).AddSeconds(15)
            while ((Get-Date) -lt $deadline -and -not (Test-RelayHealth)) { Start-Sleep -Milliseconds 400 }
            if (-not (Test-RelayHealth)) { Write-ServiceLog "Relay не ответил за 15 с — повторю на следующем круге" }
        }

        if (-not (Test-AgentHealth)) {
            if ($script:AgentProc -and -not $script:AgentProc.HasExited) {
                try { & taskkill /PID $script:AgentProc.Id /T /F 2>$null | Out-Null } catch { }
                Start-Sleep -Milliseconds 700
            }
            $orphans = Stop-OrphanCloudflared
            if ($orphans -gt 0) {
                Write-ServiceLog "Убрано осиротевших cloudflared: $orphans"
                Start-Sleep -Milliseconds 400
            }
            $script:AgentProc = Start-AgentProcess
            $deadline = (Get-Date).AddSeconds(20)
            while ((Get-Date) -lt $deadline -and -not (Test-AgentHealth)) { Start-Sleep -Milliseconds 500 }
            if (-not (Test-AgentHealth)) { Write-ServiceLog "Агент не ответил за 20 с — повторю на следующем круге" }
        }

        Start-Sleep -Seconds 5
    }
} finally {
    Write-ServiceLog "Супервизор EXITY остановлен"
    try { $mutex.ReleaseMutex() } catch { }
    $mutex.Dispose()
}
