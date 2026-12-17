#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

mkdir -p setup config brand languages

PY_CMD=""
if command -v python3 >/dev/null 2>&1; then
    PY_CMD="python3"
elif [ -x "/opt/homebrew/bin/python3" ]; then
    PY_CMD="/opt/homebrew/bin/python3"
elif [ -x "/usr/local/bin/python3" ]; then
    PY_CMD="/usr/local/bin/python3"
fi

if [ -z "$PY_CMD" ]; then
    echo "Python3 nicht gefunden. Installiere Python automatisch..."
    if command -v brew >/dev/null 2>&1; then
        brew install python@3.12
    else
        PKG_PATH="setup/python3-installer.pkg"
        PKG_URL="https://www.python.org/ftp/python/3.12.8/python-3.12.8-macos11.pkg"
        curl -fsSL "$PKG_URL" -o "$PKG_PATH"
        sudo installer -pkg "$PKG_PATH" -target /
        rm -f "$PKG_PATH"
    fi

    if command -v python3 >/dev/null 2>&1; then
        PY_CMD="python3"
    elif [ -x "/opt/homebrew/bin/python3" ]; then
        PY_CMD="/opt/homebrew/bin/python3"
    elif [ -x "/usr/local/bin/python3" ]; then
        PY_CMD="/usr/local/bin/python3"
    fi
fi

if [ -z "$PY_CMD" ]; then
    echo "[FEHLER] Automatische Python-Installation fehlgeschlagen."
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "Erstelle lokale Python-Umgebung..."
    "$PY_CMD" -m venv .venv
fi

if [ -f "setup/requirements.txt" ]; then
    echo "Installiere Abhängigkeiten aus setup/requirements.txt..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r "setup/requirements.txt"
fi

exec .venv/bin/python start.py
