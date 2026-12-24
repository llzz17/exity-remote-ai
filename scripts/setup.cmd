@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo [ERROR] setup failed with exit code %RC%. Read the message above.
if "%RC%"=="0" echo Setup finished. Now run install-service.cmd
pause
endlocal & exit /b %RC%
