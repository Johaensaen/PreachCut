#!/usr/bin/env python3
"""PreachCut entrypoint: launches the local HTTP server or prepares offline packages (--vorbereiten)."""

import argparse
import os
import subprocess
import sys
import threading
import webbrowser

import media_ai
from preachcut.config import (
    DEFAULT_PORT,
    MODELS_DIR,
    OUT,
    PACKAGES_DIR,
    REQUIREMENTS_FILE,
    WORK,
    ensure_dirs,
    get_settings,
    resolve_port,
)
from preachcut.jobs import start_auto_model_setup
from preachcut.rendering import resolve_ffmpeg
from preachcut.server import H, QuietThreadingHTTPServer


def prepare_offline():
    ensure_dirs()
    PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    print("\n[1/2] Lade Python-Pakete (Wheels) für den Offline-Einsatz...")
    if REQUIREMENTS_FILE.exists():
        cmd = [sys.executable, "-m", "pip", "download", "-r", str(REQUIREMENTS_FILE), "-d", str(PACKAGES_DIR)]
        res = subprocess.run(cmd)
        if res.returncode != 0:
            print(f"[WARN] Einige Pakete konnten nicht geladen werden (Exit-Code {res.returncode}).")
    else:
        print(f"[WARN] {REQUIREMENTS_FILE} nicht gefunden – überspringe Paket-Download.")

    print("\n[2/2] Lade lokale KI-Modelle (Qwen2-1.5B + YuNet Face Detection)...")
    last_pct = {"val": -1}

    def _progress(msg, current, total):
        if total and total > 1:
            pct = int(100 * current / total)
            if pct >= last_pct["val"] + 10 or pct == 100:
                last_pct["val"] = pct
                print(f"  {msg} ({pct}%)")
        else:
            print(f"  {msg}")

    try:
        hl_model, face_model = media_ai.prepare_models(MODELS_DIR, progress=_progress)
        print(f"\n[OK] Offline-Vorbereitung abgeschlossen:")
        print(f"  - Pakete:         {PACKAGES_DIR}")
        print(f"  - Textmodell:     {hl_model}")
        print(f"  - Gesichtsmodell: {face_model}")
    except Exception as exc:
        print(f"\n[FEHLER] Modell-Download fehlgeschlagen: {exc}")
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="PreachCut – lokaler KI-Predigt-Video-Editor")
    parser.add_argument(
        "--vorbereiten",
        action="store_true",
        help="Lädt Python-Pakete und lokale KI-Modelle einmalig für den Offline-Einsatz herunter."
    )
    args = parser.parse_args(argv)

    if args.vorbereiten:
        sys.exit(prepare_offline())

    ensure_dirs()
    resolve_ffmpeg()
    port = resolve_port(DEFAULT_PORT)
    lan_enabled = os.environ.get("PREACHCUT_HOST") == "0.0.0.0" or bool(get_settings().get("lan_access_enabled", False))
    bind_host = "0.0.0.0" if lan_enabled else "127.0.0.1"
    WORK.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    srv = QuietThreadingHTTPServer((bind_host, port), H)
    url = f"http://127.0.0.1:{port}"
    print(f"\nPreachCut running on {bind_host}:{port} ({url})")
    start_auto_model_setup(print_console=True)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    main()
