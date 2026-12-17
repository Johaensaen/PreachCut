@echo off
setlocal
cd /d "%~dp0"

if not exist "setup" mkdir "setup"
if not exist "config" mkdir "config"
if not exist "brand" mkdir "brand"
if not exist "languages" mkdir "languages"

set "PY_CMD="
py -3 --version >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python --version >nul 2>nul && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo Python nicht gefunden. Installiere Python 3 automatisch...
    where winget >nul 2>nul
    if %errorlevel%==0 (
        winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
    ) else (
        set "PY_INST=setup\python-installer.exe"
        set "PY_URL=https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
        powershell -NoProfile -Command "Invoke-WebRequest -Uri '%PY_URL%' -OutFile '%PY_INST%'"
        if exist "%PY_INST%" (
            "%PY_INST%" /passive InstallAllUsers=0 PrependPath=1 Include_test=0
            del /f /q "%PY_INST%" >nul 2>nul
        )
    )

    set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%PATH%"
    py -3 --version >nul 2>nul && set "PY_CMD=py -3"
    if not defined PY_CMD (
        python --version >nul 2>nul && set "PY_CMD=python"
    )
    if not defined PY_CMD if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
        set "PY_CMD=%LocalAppData%\Programs\Python\Python312\python.exe"
    )
)

if not defined PY_CMD (
    echo [FEHLER] Automatische Python-Installation fehlgeschlagen. Bitte neu starten.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Erstelle lokale Python-Umgebung mit %PY_CMD%...
    %PY_CMD% -m venv .venv
)

if exist "setup\requirements.txt" (
    echo Installiere Abhaengigkeiten aus setup\requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r "setup\requirements.txt"
)

".venv\Scripts\python.exe" start.py
pause
