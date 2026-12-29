@echo off
setlocal
set "UI_DIR=%~dp0"
set "SDK_DIR=%UI_DIR%sdk"
set "PY=%UI_DIR%.runtime\python\python.exe"

if not exist "%PY%" (
    echo [collector-cli] ERROR: Missing bundled Python runtime: %PY%
    exit /b 1
)

set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH=%SDK_DIR%;%UI_DIR%"

"%PY%" -s -B -m collector.apps.cli %*
