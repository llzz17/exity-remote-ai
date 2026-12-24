@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0show-link.ps1" %*
endlocal
