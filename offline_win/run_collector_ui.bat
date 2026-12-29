@echo off
setlocal
set "UI_DIR=%~dp0"
set "SDK_DIR=%UI_DIR%sdk"
set "PY=%UI_DIR%.runtime\python\python.exe"

if not exist "%PY%" (
    echo [collector-ui] ERROR: Missing bundled Python runtime: %PY%
    echo [collector-ui] Please re-extract the full Windows offline ZIP archive.
    pause
    exit /b 1
)

set "PYTHONHOME="
set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH=%UI_DIR%;%SDK_DIR%"
set "QT_PLUGIN_PATH=%UI_DIR%.runtime\python\Lib\site-packages\PySide6\plugins"

if "%~1"=="--check" goto check

"%PY%" -s -B -m collector_ui %*
if errorlevel 1 pause
exit /b %errorlevel%

:check
"%PY%" -s -B -c "import sys, PySide6, usb.core, libusb_package; assert libusb_package.get_libusb1_backend() is not None, 'libusb backend unavailable'; import av, numpy, pyarrow, serial, yaml, comtypes; from collector_ui.main_window import MainWindow; from collector.storage.config import ReferenceConfig; ReferenceConfig.parse(); print('PC UI Windows Offline ready:', sys.executable, 'Qt', PySide6.__version__)"
exit /b %errorlevel%
