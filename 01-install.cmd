@echo off
setlocal
cd /d "%~dp0"
title Sentinel RGBT - Windows 11 Setup
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\setup.ps1"
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" echo Setup failed. Keep this window for diagnostics.
pause
exit /b %RESULT%
