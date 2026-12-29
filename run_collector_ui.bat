@echo off
setlocal
set "UI_DIR=%~dp0"
set "RUNTIME_DIR=%UI_DIR%.runtime"

if exist "%UI_DIR%sdk\collector" (
    set "SDK_DIR=%UI_DIR%sdk"
) else if exist "%UI_DIR%..\collector-sdk\collector" (
    set "SDK_DIR=%UI_DIR%..\collector-sdk"
) else (
    set "SDK_DIR=%UI_DIR%..\sdk"
)

if defined COLLECTOR_UI_PYTHON (
    set "PY=%COLLECTOR_UI_PYTHON%"
) else if exist "%RUNTIME_DIR%\venv\Scripts\python.exe" (
    set "PY=%RUNTIME_DIR%\venv\Scripts\python.exe"
) else (
    set "PY=python"
)

set "PYTHONPATH=%UI_DIR%;%SDK_DIR%;%PYTHONPATH%"
if "%~1"=="--check" goto check
"%PY%" -m collector_ui %*
exit /b %errorlevel%

:check
"%PY%" -c "import sys, PySide6, usb.core, libusb_package; assert libusb_package.get_libusb1_backend() is not None, 'libusb backend unavailable'; import av, numpy, pyarrow, serial, yaml; from collector_ui.main_window import MainWindow; from collector.storage.config import ReferenceConfig; ReferenceConfig.parse(); print('PC UI / SDK environment ready:', sys.executable, 'Qt', PySide6.__version__)"
exit /b %errorlevel%
