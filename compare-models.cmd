@echo off
setlocal
cd /d "%~dp0"
echo Jason Local AI - compare the running model on synthetic prompts
echo.
echo Start Jason Local AI first (Start Jason Local AI.cmd) and wait until it says ready.
echo This sends six synthetic requests to 127.0.0.1:8080 only. Your projects are not used.
echo.
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. See README.md for the official Python download.
  pause
  exit /b 1
)
py -3 -m local_ai.compare
echo.
pause
