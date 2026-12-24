[CmdletBinding()]
param(
    [switch]$Uninstall,
    [switch]$StartNow,
    [string]$RelayWsUrl = "",
    [string]$RelayHttpUrl = "",
    [string]$PublicRelayUrl = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonW)) { throw "Не найдено .venv. Сначала запустите .\scripts\setup.ps1" }

$StartupDir = [Environment]::GetFolderPath("Startup")
$ShortcutPath = Join-Path $StartupDir "EXITY Remote AI.lnk"
$ProgramsDir = [Environment]::GetFolderPath("Programs")
$PanelShortcut = Join-Path $ProgramsDir "EXITY Remote AI — Панель управления.url"
$Shell = New-Object -ComObject WScript.Shell

if ($Uninstall) {
    if (Test-Path $ShortcutPath) { Remove-Item $ShortcutPath -Force; Write-Host "Автозапуск EXITY удалён." -ForegroundColor Green }
    else { Write-Host "Автозапуск EXITY не был установлен." -ForegroundColor DarkGray }
    if (Test-Path $PanelShortcut) { Remove-Item $PanelShortcut -Force; Write-Host "Ярлык панели в меню «Пуск» удалён." -ForegroundColor Green }
    exit 0
}

if ($RelayWsUrl -or $RelayHttpUrl -or $PublicRelayUrl) {
    $cfgArgs = @("-m", "exity_agent.configure")
    if ($RelayWsUrl) { $cfgArgs += @("--relay-ws", $RelayWsUrl) }
    if ($RelayHttpUrl) { $cfgArgs += @("--relay-http", $RelayHttpUrl) }
    if ($PublicRelayUrl) { $cfgArgs += @("--public-url", $PublicRelayUrl) }
    & $Python @cfgArgs
    if ($LASTEXITCODE -ne 0) { throw "Не удалось сохранить параметры relay" }
}

# Убедимся, что конфигурация создана
& $Python -c "from exity_agent.config import load_config; load_config()"
if ($LASTEXITCODE -ne 0) { throw "Не удалось инициализировать конфигурацию агента" }

$shortcut = $Shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $PythonW
$shortcut.Arguments = "-m exity_agent"
$shortcut.WorkingDirectory = $Root
$shortcut.WindowStyle = 7
$shortcut.Description = "EXITY REMOTE AI — Windows Agent (фон + трей)"
$shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
$shortcut.Save()

# Ярлык локальной панели в меню «Пуск» (ссылка с токеном этого ПК)
$panelUrl = & $Python -c "from exity_agent.config import load_config; c=load_config(); print(f'http://127.0.0.1:{c.local_ui_port}/?token={c.local_admin_token}')"
if ($LASTEXITCODE -eq 0 -and $panelUrl) {
    $panelUrl = ($panelUrl | Select-Object -Last 1).Trim()
    $urlContent = "[InternetShortcut]`r`nURL=$panelUrl`r`nIconFile=$env:SystemRoot\System32\shell32.dll`r`nIconIndex=13`r`n"
    [System.IO.File]::WriteAllText($PanelShortcut, $urlContent, [System.Text.Encoding]::ASCII)
    Write-Host "Ярлык «EXITY Remote AI — Панель управления» создан в меню «Пуск»." -ForegroundColor Green
}
Write-Host "Автозапуск при входе в Windows установлен: $ShortcutPath" -ForegroundColor Green
Write-Host "Агент запустится в фоне (без окна), иконка EXITY появится в системном трее." -ForegroundColor Green
Write-Host "Локальная панель: иконка в трее → «Открыть панель» или ярлык в меню «Пуск»." -ForegroundColor Green
Write-Host "Удалить автозапуск: .\scripts\install-agent.ps1 -Uninstall" -ForegroundColor DarkGray

if ($StartNow) {
    Start-Process -FilePath $PythonW -ArgumentList @("-m", "exity_agent") -WorkingDirectory $Root
    Write-Host "Агент запущен в фоне." -ForegroundColor Green
}
