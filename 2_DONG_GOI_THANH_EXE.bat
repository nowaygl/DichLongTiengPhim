@echo off
chcp 65001 >nul
title Dong goi Dich va Long tieng Video (.EXE)
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
)
".venv\Scripts\pip.exe" install pyinstaller
".venv\Scripts\pyinstaller.exe" --noconfirm --clean DichVaLongTiengVideo.spec
if errorlevel 1 (
    pause
    exit /b 1
)
explorer "%~dp0dist\DichVaLongTiengVideo"
pause
