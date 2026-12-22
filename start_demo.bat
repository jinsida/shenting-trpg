@echo off
chcp 65001 >nul
cd /d "%~dp0"
set ENGINE_MOCK=1
set PYTHONDONTWRITEBYTECODE=1
python examples\quickstart_demo.py
pause
