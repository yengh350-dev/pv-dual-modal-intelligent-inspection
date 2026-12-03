@echo off
setlocal
cd /d "%~dp0"
title Sentinel RGBT - Local Platform
if not exist "%~dp0.venv-win\Scripts\python.exe" (
  echo Run 01-install.cmd first.
  pause
  exit /b 1
)
"%~dp0.venv-win\Scripts\python.exe" -u "%~dp0windows\windows_launcher.py"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
