@echo off
setlocal
cd /d "%~dp0"
echo Jason Local AI - compare the running model on synthetic prompts
echo.
echo Close Jason Local AI first. This starts the model chosen in the app, sends six
echo synthetic requests to it on 127.0.0.1:8080 only, then stops it. Your projects are not used.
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
