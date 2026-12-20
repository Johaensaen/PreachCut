@echo off
setlocal
cd /d "%~dp0"

if not exist "setup" mkdir "setup"
if not exist "config" mkdir "config"
if not exist "brand" mkdir "brand"
if not exist "languages" mkdir "languages"
if not exist "models" mkdir "models"

set "PY_CMD="
py -3 --version >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python --version >nul 2>nul && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo Python nicht gefunden. Installiere Python 3 automatisch...
    where winget >nul 2>nul
    if not errorlevel 1 (
        winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
    ) else (
        echo Lade Python 3.12 Installer herunter...
        powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile 'setup\python-installer.exe'"
        if exist "setup\python-installer.exe" (
            echo Installiere Python 3.12...
            "setup\python-installer.exe" /passive InstallAllUsers=0 PrependPath=1 Include_test=0
            del /f /q "setup\python-installer.exe" >nul 2>nul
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

set "DEPS_OK=0"
".venv\Scripts\python.exe" -c "import av, faster_whisper, gpt4all, cv2, PIL, docx, pypdf, imageio_ffmpeg, googleapiclient; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >nul 2>&1
if not errorlevel 1 set "DEPS_OK=1"

if "%DEPS_OK%"=="0" if exist "setup\requirements.txt" (
    if exist "pakete" (
        echo [INFO] Installiere Abhaengigkeiten offline aus lokalem Ordner pakete\...
        ".venv\Scripts\python.exe" -m pip install --no-index --find-links="pakete" -r "setup\requirements.txt"
    ) else (
        echo [INFO] Installiere Abhaengigkeiten aus setup\requirements.txt...
        ".venv\Scripts\python.exe" -m pip install --upgrade pip
        ".venv\Scripts\python.exe" -m pip install -r "setup\requirements.txt"
    )
)

echo [INFO] Pruefe Kompatibilitaet zwischen faster-whisper und av...
".venv\Scripts\python.exe" -c "import av, faster_whisper; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Inkompatible av/faster-whisper-Version erkannt. Installiere passende Versionen nach...
    ".venv\Scripts\python.exe" -m pip install --upgrade --disable-pip-version-check "av>=13,<16" "faster-whisper>=1.1.0"
    ".venv\Scripts\python.exe" -c "import av, faster_whisper; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >nul 2>&1
    if errorlevel 1 (
        echo [WARN] Automatische Korrektur fehlgeschlagen. Versuche Neuinstallation...
        ".venv\Scripts\python.exe" -m pip install --force-reinstall --no-cache-dir --disable-pip-version-check "av>=13,<16" "faster-whisper>=1.1.0"
    )
)

".venv\Scripts\python.exe" start.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [FEHLER] start.py wurde mit Code %EXIT_CODE% beendet.
)
pause
exit /b %EXIT_CODE%
