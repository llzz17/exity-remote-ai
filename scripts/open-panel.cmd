@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0open-panel.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [ERROR] open-panel failed with exit code %RC%. Read the message above.
  pause
)
endlocal & exit /b %RC%
