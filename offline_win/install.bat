@echo off
setlocal
echo [collector-ui] Windows offline bundle includes its own Python runtime; running self-check...
call "%~dp0run_collector_ui.bat" --check
if errorlevel 1 (
    echo [collector-ui] Self-check failed. Please re-extract the archive cleanly.
    pause
    exit /b 1
)
echo [collector-ui] Ready. Double-click run_collector_ui.bat to launch.
