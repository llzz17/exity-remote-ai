[CmdletBinding()]
param(
    [switch]$Start,
    [switch]$Uninstall,
    [switch]$Status,
    [switch]$PauseAtEnd,
    [string]$TaskName = "ExityRemoteAI"
)

# Установка постоянной фоновой службы EXITY REMOTE AI (планировщик Windows).
# Служба работает независимо от терминала/DSH: после входа в Windows сама
# запускает локальный relay, агента и публичный туннель Cloudflare, а при падении
# перезапускает их. Закрытие терминала или ассистента не останавливает приложение.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
$DataRoot = Join-Path $Root ".local-data"
$AgentData = Join-Path $DataRoot "agent"

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Pause-If-Requested {
    if ($PauseAtEnd) {
        try { Read-Host "Нажмите Enter, чтобы закрыть окно" | Out-Null } catch { }
    }
}

if (-not $Status -and -not (Test-Admin)) {
    $argLine = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -PauseAtEnd"
    if ($Start) { $argLine += " -Start" }
    if ($Uninstall) { $argLine += " -Uninstall" }
    if ($TaskName -ne "ExityRemoteAI") { $argLine += " -TaskName `"$TaskName`"" }
    try {
        Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList $argLine | Out-Null
    } catch {
        Write-Host "Не удалось запросить права администратора. Запустите PowerShell от имени администратора." -ForegroundColor Red
        exit 1
    }
    exit 0
}

function Show-ExityStatus {
    $configured = $true
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $taskState = if ($task) { [string]$task.State } else { "не установлена" }
    $lastRunText = "—"
    $lastResult = "—"
    if ($task) {
        $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($info) {
            if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) { $lastRunText = $info.LastRunTime.ToString("yyyy-MM-dd HH:mm:ss") }
            $lastResult = [string]$info.LastTaskResult
        }
    }
    $relayOk = $false
    try { $relayOk = [bool](Invoke-RestMethod -Uri "http://127.0.0.1:8787/api/health" -TimeoutSec 2 -ErrorAction Stop).ok } catch { }
    $agentOk = $false
    try { $agentOk = [bool](Invoke-RestMethod -Uri "http://127.0.0.1:8790/api/health" -TimeoutSec 2 -ErrorAction Stop).ok } catch { }
    $cfg = $null
    $stateObj = $null
    $cfgPath = Join-Path $AgentData "config.json"
    if (Test-Path $cfgPath) {
        try {
            $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $stateObj = Invoke-RestMethod -Uri "http://127.0.0.1:8790/api/state" -Headers @{ "X-Exity-Token" = $cfg.local_admin_token } -TimeoutSec 2 -ErrorAction Stop
        } catch { $stateObj = $null }
    }

    Write-Host ""
    Write-Host "EXITY REMOTE AI — состояние" -ForegroundColor Cyan
    Write-Host ("Задача {0}: {1} (последний запуск: {2}, код: {3})" -f $TaskName, $taskState, $lastRunText, $lastResult)
    Write-Host ("Relay 127.0.0.1:8787: {0}" -f $(if ($relayOk) { "работает" } else { "НЕ работает" }))
    Write-Host ("Агент 127.0.0.1:8790: {0}" -f $(if ($agentOk) { "работает" } else { "НЕ работает" }))
    if ($stateObj) {
        $tunnel = $stateObj.tunnel
        $tunnelState = if ($tunnel) { [string]$tunnel.state } else { "disabled" }
        $tunnelText = switch ($tunnelState) {
            "running" { "активен — " + $tunnel.url }
            "starting" { "запускается…" }
            "error" { "ошибка — " + $tunnel.error }
            "disabled" { "выключен (только локальная сеть)" }
            default { $tunnelState }
        }
        $aiText = if ($stateObj.ai -and $stateObj.ai.configured) { "настроен" } else { "не настроен" }
        $remoteText = if ($stateObj.remoteEnabled) { "включён" } else { "выключен" }
        Write-Host ("Телефонов в сети: {0}; доступ: {1}; DeepSeek: {2}" -f $stateObj.phonesOnline, $remoteText, $aiText)
        Write-Host ("Публичный адрес этого ПК: {0}" -f $stateObj.publicUrl)
        Write-Host ("Туннель Cloudflare: {0}" -f $tunnelText)
    } else {
        Write-Host "Агент не отвечает — локальная панель недоступна."
    }
    if ($taskState -eq "не установлена" -and -not $configured) { Write-Host "Служба не установлена." }
    Write-Host "Локальная панель: .\scripts\open-panel.cmd  (или http://127.0.0.1:8790/ с токеном из .local-data\agent\config.json)" -ForegroundColor DarkGray
    return ($relayOk -and $agentOk)
}

function Stop-ExityProcesses {
    $count = 0
    $all = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    # Не трогаем себя и своих предков (например, если команда установки вызвана из оболочки,
    # в командной строке которой тоже встречается имя скрипта службы).
    $parentByPid = @{}
    foreach ($item in $all) { $parentByPid[[int]$item.ProcessId] = [int]$item.ParentProcessId }
    $protected = New-Object System.Collections.Generic.HashSet[int]
    $cur = $PID
    for ($i = 0; $i -lt 16 -and $cur -and -not $protected.Contains($cur); $i++) {
        [void]$protected.Add($cur)
        $cur = $parentByPid[$cur]
    }
    $procs = $all | Where-Object {
        -not $protected.Contains([int]$_.ProcessId) -and (
            ($_.Name -match '^python' -and $_.CommandLine -match 'exity_agent|exity_relay') -or
            ($_.Name -eq 'cloudflared.exe' -and $_.CommandLine -match 'tunnel' -and $_.CommandLine -match '127\.0\.0\.1:8787') -or
            ($_.Name -match '^powershell' -and $_.CommandLine -match '-File\s+.*exity-service\.ps1')
        )
    }
    foreach ($p in $procs) {
        try {
            & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null
            $count += 1
        } catch { }
    }
    return $count
}

if ($Status) {
    $healthy = Show-ExityStatus
    Pause-If-Requested
    if ($healthy) { exit 0 } else { exit 1 }
}

if ($Uninstall) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Задача $TaskName удалена." -ForegroundColor Green
    } else {
        Write-Host "Задача $TaskName не была установлена."
    }
    $stopped = Stop-ExityProcesses
    Write-Host "Остановлено процессов EXITY: $stopped"
    Write-Host "Данные и настройки остались в .local-data (при желании удалите вручную)."
    Pause-If-Requested
    exit 0
}

if (-not (Test-Path $Python)) {
    Write-Host "Не найден .venv. Сначала запустите .\scripts\setup.cmd" -ForegroundColor Red
    exit 1
}
$index = Join-Path $Root "apps\mobile\dist\index.html"
if (-not (Test-Path $index)) {
    Write-Host "PWA не собрана (apps\mobile\dist). Запустите .\scripts\setup.cmd" -ForegroundColor Red
    exit 1
}
$cloudflared = Join-Path $Root "bin\cloudflared.exe"
if (-not (Test-Path $cloudflared)) {
    Write-Host "cloudflared не найден — скачиваю для публичного доступа без VPS..."
    try {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "scripts\download-cloudflared.ps1")
    } catch { }
    if (-not (Test-Path $cloudflared)) { Write-Warning "cloudflared не скачан — будет доступен только LAN-режим (QR с локальным адресом)." }
}

# Локальный адрес для fallback (если туннель недоступен): IP компьютера в текущей сети.
$lanIp = "127.0.0.1"
try {
    $route = Find-NetRoute -RemoteIPAddress "1.1.1.1" -ErrorAction Stop | Select-Object -First 1
    if ($route -and $route.IPAddress -and $route.IPAddress -notmatch '^127\.') { $lanIp = [string]$route.IPAddress }
} catch { }
if ($lanIp -eq "127.0.0.1") {
    try {
        $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } | Select-Object -First 1 -ExpandProperty IPAddress
        if ($ip) { $lanIp = $ip }
    } catch { }
}
$publicUrl = "http://${lanIp}:8787"
Write-Host "Локальный адрес (запасной, если туннель выключен): $publicUrl" -ForegroundColor DarkGray

$cfgArgs = @("-m", "exity_agent.configure", "--data-dir", $AgentData, "--relay-ws", "ws://127.0.0.1:8787/ws", "--public-url", $publicUrl)
if (Test-Path $cloudflared) {
    $cfgArgs += @("--tunnel-enabled", "--cloudflared-path", "bin\cloudflared.exe")
} else {
    $cfgArgs += @("--tunnel-disabled")
}
& $Python @cfgArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "Не удалось сохранить конфигурацию агента." -ForegroundColor Red
    exit 1
}

$serviceScript = Join-Path $Root "scripts\exity-service.ps1"
$argument = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$serviceScript`""
$userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argument -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "EXITY Remote AI: локальный relay, агент и публичный туннель Cloudflare" -Force | Out-Null
Write-Host "Задача $TaskName зарегистрирована: автозапуск при входе $userId с правами администратора." -ForegroundColor Green

if ($Start) {
    try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
    $stopped = Stop-ExityProcesses
    if ($stopped -gt 0) {
        Write-Host "Остановлено прежних процессов EXITY: $stopped"
        Start-Sleep -Seconds 1
    }
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Запускаю службу и жду публичный адрес..." -ForegroundColor Cyan
    $deadline = (Get-Date).AddSeconds(75)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 900
        try {
            $cfgNow = Get-Content (Join-Path $AgentData "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
            $st = Invoke-RestMethod -Uri "http://127.0.0.1:8790/api/state" -Headers @{ "X-Exity-Token" = $cfgNow.local_admin_token } -TimeoutSec 2 -ErrorAction Stop
            if ($st.relay.connected -and $st.tunnel) {
                $tstate = [string]$st.tunnel.state
                if ($tstate -eq "running" -or $tstate -eq "error" -or $tstate -eq "disabled") { break }
            }
        } catch { }
    }
    $null = Show-ExityStatus
    Write-Host ""
    Write-Host "Дальше: .\scripts\open-panel.cmd — нажмите «Подготовить привязку телефона по QR-коду»." -ForegroundColor Green
} else {
    Write-Host "Служба установлена. Запустить сейчас:  .\scripts\install-service.ps1 -Start" -ForegroundColor Cyan
    Write-Host "Проверить состояние: .\scripts\install-service.ps1 -Status" -ForegroundColor Cyan
}
Pause-If-Requested
