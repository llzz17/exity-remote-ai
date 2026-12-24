@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0open-panel.ps1" %*
endlocal

