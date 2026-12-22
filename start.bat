@echo off
setlocal
title 深庭 COC 引擎
cd /d "%~dp0"

set "PYEXE=python"

rem Force UTF-8 so JSON/prompt files never garble on Chinese Windows
set PYTHONUTF8=1

"%PYEXE%" -c "import fastapi" >nul 2>nul
if errorlevel 1 goto install

echo [1/2] Dependencies OK.
goto run

:install
echo [1/2] Installing dependencies, please wait...
"%PYEXE%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Install failed. Check your network and run again.
    pause
    exit /b 1
)

:run
echo [2/2] Starting engine on http://127.0.0.1:8000 ...
"%PYEXE%" main.py
echo.
echo Engine exited. Press any key to close.
pause >nul
