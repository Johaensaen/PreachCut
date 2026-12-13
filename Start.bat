@echo off
cd /d "%~dp0"

:: 1. Check if Python 3 is already available
set "PYTHON="
where py >nul 2>nul && set "PYTHON=py -3"
if not defined PYTHON (
    where python >nul 2>nul && set "PYTHON=python"
)

:: 2. If Python is missing, try automatic installation via winget
if not defined PYTHON (
    echo Python 3 was not found on this system.
    where winget >nul 2>nul
    if %errorlevel% equ 0 (
        echo Installing Python 3 automatically via winget...
        winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
        if %errorlevel% neq 0 (
            echo.
            echo ERROR: Automatic Python installation failed.
            echo Please install Python 3 manually from https://www.python.org/downloads/
            echo Make sure "Add python.exe to PATH" is checked during setup.
            pause
            exit /b 1
        )
        echo Python installed. Refreshing environment...
        set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%PATH%"
        where py >nul 2>nul && set "PYTHON=py -3"
        if not defined PYTHON (
            where python >nul 2>nul && set "PYTHON=python"
        )
    ) else (
        echo.
        echo ERROR: Python 3 is missing and winget is not available.
        echo Please download and install Python 3 from https://www.python.org/downloads/
        echo Make sure "Add python.exe to PATH" is checked during setup.
        pause
        exit /b 1
    )
)

if not defined PYTHON (
    echo.
    echo ERROR: Python was installed, but could not be detected in this session.
    echo Please close this window and run Start.bat again.
    pause
    exit /b 1
)

:: 3. Create virtual environment and install dependencies if missing
if not exist ".venv" (
    echo First run: Creating virtual environment and installing packages...
    %PYTHON% -m venv .venv
    .venv\Scripts\python -m pip install --upgrade pip
    if exist "requirements.txt" (
        .venv\Scripts\python -m pip install -r requirements.txt
    ) else (
        .venv\Scripts\python -m pip install "numpy<2" imageio-ffmpeg faster-whisper av gpt4all opencv-python-headless
    )

    if errorlevel 1 (
        echo.
        echo ERROR: Package installation failed!
        echo Removing broken environment. Please check requirements.txt and try again.
        rmdir /s /q .venv
        pause
        exit /b 1
    )

    echo Installation completed!
) else (
    .venv\Scripts\python -m pip install --upgrade pip -q
    if exist "requirements.txt" (
        .venv\Scripts\python -m pip install -r requirements.txt -q
    )
)

:: 4. Start PreachCut interactively (handles port conflicts and opens browser automatically)
echo Starting PreachCut...
.venv\Scripts\python start.py
pause
