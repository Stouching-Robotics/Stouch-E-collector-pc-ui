@echo off
setlocal
set "BUNDLE_DIR=%~dp0"
set "RUNTIME_DIR=%BUNDLE_DIR%.runtime"

if not exist "%BUNDLE_DIR%sdk\collector" (
    echo [install] ERROR: sdk\collector directory not found. Run git submodule update --init --recursive or download a release bundle.
    exit /b 1
)

if not exist "%RUNTIME_DIR%\venv\Scripts\python.exe" (
    echo [install] Creating virtual environment under .runtime\venv...
    python -m venv "%RUNTIME_DIR%\venv"
    if errorlevel 1 exit /b 1
)

set "PY=%RUNTIME_DIR%\venv\Scripts\python.exe"
"%PY%" -m pip install -e "%BUNDLE_DIR%sdk[windows,reference,codecs-ffmpeg]"
if errorlevel 1 exit /b 1
"%PY%" -m pip install --no-deps -e "%BUNDLE_DIR%."
if errorlevel 1 exit /b 1
"%PY%" -m pip install "PySide6-Essentials>=6.6,!=6.12.0" "av>=12"
if errorlevel 1 exit /b 1

call "%BUNDLE_DIR%run_collector_ui.bat" --check
if errorlevel 1 exit /b 1
echo Installed successfully. Start with: run_collector_ui.bat
