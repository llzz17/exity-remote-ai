@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-service.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [ERROR] install-service failed with exit code %RC%. Read the message above.
  echo Tip: first run setup.cmd in this folder if you downloaded a fresh copy.
  pause
)
endlocal & exit /b %RC%
