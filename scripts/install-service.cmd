@echo off
setlocal
rem Без аргументов (двойной клик) — установить службу и сразу запустить её.
if "%~1"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-service.ps1" -Start -PauseAtEnd
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-service.ps1" %*
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [ERROR] install-service failed with exit code %RC%. Read the message above.
  echo Tip: first run setup.cmd in this folder if you downloaded a fresh copy.
  pause
)
endlocal & exit /b %RC%
