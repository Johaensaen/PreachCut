"""Temporäres Debug-Protokoll: wird bei jeder neuen Session überschrieben.

Zweck: Zeiten pro Stufe und pro FFmpeg-Schritt sichtbar machen, damit
langsame Blöcke gezielt optimiert werden können statt pauschal.
Datei: logs/preachcut-debug.log (lokal, in .gitignore).
"""

import threading
import time
from datetime import datetime
from pathlib import Path

from .config import BASE

LOG_FILE = BASE / "logs" / "preachcut-debug.log"
_lock = threading.Lock()
_started = None


def reset(session=""):
    global _started
    _started = time.time()
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOG_FILE.write_text(
            f"PreachCut Debug-Protokoll\n"
            f"Start: {datetime.now():%Y-%m-%d %H:%M:%S}  Session: {session}\n"
            f"{'=' * 60}\n",
            encoding="utf-8")
    except Exception:
        pass


def log(message):
    elapsed = time.time() - _started if _started else 0
    line = f"[{elapsed:8.1f}s] {message}\n"
    try:
        with _lock:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        pass
    print("[Debug]", message, flush=True)
