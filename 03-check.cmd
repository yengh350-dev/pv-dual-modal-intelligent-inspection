@echo off
setlocal
cd /d "%~dp0"
title Sentinel RGBT - Diagnostics
if not exist "%~dp0.venv-win\Scripts\python.exe" (
  echo Run 01-install.cmd first.
  pause
  exit /b 1
)
"%~dp0.venv-win\Scripts\python.exe" "%~dp0windows\windows_launcher.py" --check
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
