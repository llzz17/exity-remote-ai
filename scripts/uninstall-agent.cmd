@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-agent.ps1" -Uninstall %*
endlocal

