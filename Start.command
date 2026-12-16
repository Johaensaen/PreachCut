#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

mkdir -p setup config brand languages

if [ ! -x ".venv/bin/python" ]; then
    echo "Erstelle lokale Python-Umgebung..."
    python3 -m venv .venv
fi

if [ -f "setup/requirements.txt" ]; then
    echo "Prüfe Abhängigkeiten aus setup/requirements.txt..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r setup/requirements.txt
fi

exec .venv/bin/python start.py
