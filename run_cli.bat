@echo off
setlocal
set "UI_DIR=%~dp0"
set "SDK_DIR=%UI_DIR%sdk"
if not exist "%SDK_DIR%\collector" set "SDK_DIR=%UI_DIR%..\sdk"
if exist "%UI_DIR%.runtime\venv\Scripts\python.exe" (
    set "PY=%UI_DIR%.runtime\venv\Scripts\python.exe"
) else (
    set "PY=python"
)
set "PYTHONPATH=%SDK_DIR%;%UI_DIR%;%PYTHONPATH%"
"%PY%" -m collector.apps.cli %*
