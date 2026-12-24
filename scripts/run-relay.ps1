[CmdletBinding()]
param(
    [int]$Port = 8787,
    [string]$StaticDir = "",
    [string]$BindHost = "0.0.0.0",
    [string]$DataDir = ""
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Не найдено .venv. Сначала запустите .\scripts\setup.ps1" }
if (-not $StaticDir) { $StaticDir = Join-Path $Root "apps\mobile\dist" }
if (-not $DataDir) { $DataDir = Join-Path $Root ".local-data\relay" }
$env:EXITY_RELAY_DATA_DIR = $DataDir
$env:EXITY_RELAY_STATIC_DIR = $StaticDir
$env:EXITY_RELAY_HOST = $BindHost
$env:EXITY_RELAY_PORT = "$Port"
& $Python -m exity_relay
