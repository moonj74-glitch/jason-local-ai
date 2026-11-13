@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title Jason Local AI - self-check
echo Close Jason Local AI first if it is running, so this check can start and stop the model itself.
echo.
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. See README.md for the official Python download.
  pause
  exit /b 1
)
py -3 -m local_ai.selfcheck
echo.
pause
