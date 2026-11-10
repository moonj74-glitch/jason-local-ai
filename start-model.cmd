@echo off
setlocal
cd /d "%~dp0"
echo Jason Local AI - start the chosen local model
echo.
echo The first time, paste the full path to llama-server.exe and to a .gguf model.
echo After that, choose models in the app under Model, then double-click this file again.
echo Do not use a model or program stored in a cloud-synced folder.
echo.
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. See README.md for the official Python download.
  pause
  exit /b 1
)
py -3 -m local_ai.launcher
echo.
echo The model server stopped. Check messages above if it did not load.
pause
