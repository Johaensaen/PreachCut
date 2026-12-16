@echo off
setlocal
cd /d "%~dp0"

if not exist "setup" mkdir "setup"
if not exist "config" mkdir "config"
if not exist "brand" mkdir "brand"
if not exist "languages" mkdir "languages"

if not exist ".venv\Scripts\python.exe" (
    echo Erstelle lokale Python-Umgebung...
    python -m venv .venv
)

if exist "setup\requirements.txt" (
    echo Pruefe Abhaengigkeiten aus setup\requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r "setup\requirements.txt"
)

".venv\Scripts\python.exe" start.py
pause
