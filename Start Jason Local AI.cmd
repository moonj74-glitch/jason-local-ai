@echo off
setlocal
cd /d "%~dp0" || exit /b 1
title Jason Local AI
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher not found. See README.md for the official Python download.
  pause
  exit /b 1
)
py -3 -m local_ai.launcher
if errorlevel 1 pause
