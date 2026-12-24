@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-service.ps1" %*
endlocal
