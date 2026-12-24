[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$binDir = Join-Path $Root "bin"
$exe = Join-Path $binDir "cloudflared.exe"

if ((Test-Path $exe) -and -not $Force) {
    Write-Host "cloudflared уже установлен: $exe" -ForegroundColor Green
    exit 0
}

$py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Не найден .venv — сначала запустите .\scripts\setup.ps1" }
New-Item -ItemType Directory -Force -Path $binDir | Out-Null
$tmp = "${exe}.download"
$pyScript = Join-Path $binDir "download_cloudflared_tmp.py"
$url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"

$code = @'
import sys
import httpx

url, dest = sys.argv[1], sys.argv[2]
with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(180.0, connect=20.0)) as client:
    with client.stream("GET", url) as response:
        response.raise_for_status()
        total = 0
        with open(dest, "wb") as fh:
            for chunk in response.iter_bytes(1024 * 256):
                fh.write(chunk)
                total += len(chunk)
print(f"downloaded {total} bytes")
'@

Write-Host "Скачиваю cloudflared (~53 МБ) для публичного доступа без VPS..."
try {
    Set-Content -Path $pyScript -Value $code -Encoding UTF8
    & $py $pyScript $url $tmp
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmp) -or (Get-Item $tmp).Length -lt 10MB) {
        throw "загрузка не удалась (код $LASTEXITCODE)"
    }
    Move-Item -Force -Path $tmp -Destination $exe
    $ver = & $exe --version 2>&1 | Select-Object -First 1
    Write-Host "cloudflared установлен: $ver" -ForegroundColor Green
} catch {
    Remove-Item -Force -ErrorAction SilentlyContinue $tmp
    Write-Warning "Не удалось скачать cloudflared: $($_.Exception.Message). Будет доступен только LAN-режим."
    exit 1
} finally {
    Remove-Item -Force -ErrorAction SilentlyContinue $pyScript
}
