@echo off
setlocal
echo Jason Local AI - start a downloaded llama.cpp model
echo.
echo WARNING: this older route starts the model WITHOUT the app's key. While it runs,
echo any web page open on this computer can use the model. For everyday use, close
echo this window and double-click Start Jason Local AI.cmd instead.
echo.
echo Paste each full Windows file path and press Enter.
echo Do not use a model or program stored in a cloud-synced folder.
echo.
set /p "LAI_SERVER=Full path to llama-server.exe: "
set /p "LAI_MODEL=Full path to the Qwen3.5-4B Q4_K_M .gguf file: "
set "LAI_SERVER=%LAI_SERVER:"=%"
set "LAI_MODEL=%LAI_MODEL:"=%"
if not exist "%LAI_SERVER%" (
  echo Could not find llama-server.exe at that path.
  pause
  exit /b 1
)
if not exist "%LAI_MODEL%" (
  echo Could not find the model at that path.
  pause
  exit /b 1
)
echo.
echo Starting the model on this computer only, port 8080.
"%LAI_SERVER%" --model "%LAI_MODEL%" --host 127.0.0.1 --port 8080 --ctx-size 4096 --gpu-layers 99
echo.
echo The model server stopped. Check errors above if it did not load.
pause

