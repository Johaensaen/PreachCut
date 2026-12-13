@echo off
cd /d "%~dp0"

set "PYTHON_EXE="

:: 1. Suche nach einer echten python.exe (Store-Aliase aus WindowsApps ignorieren)
for /f "delims=" %%P in ('where python 2^>nul') do (
    echo "%%P" | findstr /i "\\WindowsApps\\" >nul
    if errorlevel 1 (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
    )
)

:: 2. Falls nicht gefunden, Python 3.12 automatisch per winget installieren
if not defined PYTHON_EXE (
    echo Python 3 wurde nicht gefunden. Pruefe winget...
    where winget >nul 2>nul
    if %errorlevel% equ 0 (
        echo Installiere Python 3.12 automatisch ueber winget...
        winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
        if %errorlevel% neq 0 (
            echo.
            echo FEHLER: Automatische Python-Installation fehlgeschlagen.
            echo Bitte lade Python 3 von https://www.python.org/downloads/ herunter
            echo und aktiviere beim Setup "Add python.exe to PATH".
            pause
            exit /b 1
        )
        set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%PATH%"
        if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
            set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python312\python.exe"
        )
    ) else (
        echo.
        echo FEHLER: Python 3 fehlt und winget ist nicht verfuegbar.
        echo Bitte installiere Python 3 von https://www.python.org/downloads/
        pause
        exit /b 1
    )
)

if not defined PYTHON_EXE (
    echo.
    echo FEHLER: python.exe konnte nicht gefunden werden.
    echo Bitte schliesse das Fenster und starte Start.bat erneut.
    pause
    exit /b 1
)

:: 3. Virtuelle Umgebung anlegen und Pakete installieren
if not exist ".venv" (
    echo First run: Creating virtual environment and installing packages...
    "%PYTHON_EXE%" -m venv .venv
    if errorlevel 1 (
        echo FEHLER: Konnte .venv nicht erstellen.
        pause
        exit /b 1
    )

    .venv\Scripts\python.exe -m pip install --upgrade pip
    if exist "requirements.txt" (
        .venv\Scripts\python.exe -m pip install -r requirements.txt
    ) else (
        .venv\Scripts\python.exe -m pip install "numpy<2" imageio-ffmpeg faster-whisper av gpt4all opencv-python-headless
    )

    if errorlevel 1 (
        echo.
        echo ERROR: Package installation failed!
        echo Removing broken environment. Please check requirements.txt and try again.
        if exist ".venv" rmdir /s /q .venv
        pause
        exit /b 1
    )

    echo Installation completed!
) else (
    .venv\Scripts\python.exe -m pip install --upgrade pip -q
    if exist "requirements.txt" (
        .venv\Scripts\python.exe -m pip install -r requirements.txt -q
    )
)

:: 4. PreachCut starten
echo Starting PreachCut...
.venv\Scripts\python.exe start.py
pause
