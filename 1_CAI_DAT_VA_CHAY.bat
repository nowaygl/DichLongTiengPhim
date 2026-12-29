@echo off
chcp 65001 >nul
title Dich va Long tieng Video v2.0
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [!] May chua co Python. Dang thu cai Python 3.11 qua Winget...
    winget install -e --id Python.Python.3.11 --silent --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo [X] Vui long tai Python 3.11 tai https://www.python.org/downloads/ (tich Add to PATH).
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)

if not exist ".venv\.deps_installed" (
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        pause
        exit /b 1
    )
    echo ok > ".venv\.deps_installed"
)

start "" ".venv\Scripts\pythonw.exe" app\main.py
exit /b 0
