#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

mkdir -p setup config brand languages models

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

DEPS_OK=0
if .venv/bin/python -c "import av, faster_whisper, gpt4all, cv2, PIL, docx, pypdf, imageio_ffmpeg, googleapiclient; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >/dev/null 2>&1; then
    DEPS_OK=1
fi

if [ "$DEPS_OK" -eq 0 ] && [ -f "setup/requirements.txt" ]; then
    if [ -d "pakete" ]; then
        echo "[INFO] Installiere Abhängigkeiten offline aus lokalem Ordner pakete/..."
        .venv/bin/python -m pip install --no-index --find-links="pakete" -r "setup/requirements.txt" || true
    else
        echo "[INFO] Installiere Abhängigkeiten aus setup/requirements.txt..."
        .venv/bin/python -m pip install --upgrade pip || true
        .venv/bin/python -m pip install -r "setup/requirements.txt" || true
    fi
fi

echo "[INFO] Prüfe Kompatibilität zwischen faster-whisper und av..."
if ! .venv/bin/python -c "import av, faster_whisper; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >/dev/null 2>&1; then
    echo "[INFO] Inkompatible av/faster-whisper-Version erkannt. Installiere passende Versionen nach..."
    .venv/bin/python -m pip install --upgrade --disable-pip-version-check "av>=13,<16" "faster-whisper>=1.1.0"
    if ! .venv/bin/python -c "import av, faster_whisper; v=tuple(int(x) for x in av.__version__.split('.')[:2] if x.isdigit()); assert (13,0) <= v < (16,0)" >/dev/null 2>&1; then
        echo "[WARN] Automatische Korrektur fehlgeschlagen. Versuche Neuinstallation..."
        .venv/bin/python -m pip install --force-reinstall --no-cache-dir --disable-pip-version-check "av>=13,<16" "faster-whisper>=1.1.0"
    fi
fi

exec .venv/bin/python start.py "$@"
