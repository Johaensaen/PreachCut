"""Quiet local HTTP server with HTTP Range streaming, offline assets, QR endpoint, and REST API."""

import contextlib
import json
import os
import subprocess
import mimetypes
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import qr_svg

from .analysis import split_scripture_for_short
from .config import (
    BASE,
    OUT,
    SLIDE_DIAG_REPORT_FILE,
    SLIDE_FINGERPRINTS_FILE,
    SLIDE_MODEL_FILE,
    STATIC_DIR,
    WORK,
    generate_missing_files,
    get_available_languages,
    get_brand,
    get_lan_ip,
    get_missing_files_report,
    get_msg,
    get_settings,
    load_json_safe,
    log_error,
    resolve_drop_destination,
    save_brand,
    save_settings,
)
@contextlib.contextmanager
def _prevent_sleep():
    """Verhindert System-Standby, solange ein Job läuft.

    Windows: SetThreadExecutionState (ES_SYSTEM_REQUIRED) im Job-Thread.
    macOS: caffeinate -i als Begleitprozess.
    Bildschirm darf ausgehen; nur der Rechner bleibt wach. Deckel schließen
    kann je nach Energie-Einstellung trotzdem Standby auslösen.
    """
    proc = None
    try:
        if sys.platform.startswith("win"):
            import ctypes
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            print("[Job] Standby-Schutz aktiv (Windows): Rechner bleibt wach, bis der Job fertig ist.", flush=True)
        elif sys.platform == "darwin":
            proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print("[Job] Standby-Schutz aktiv (macOS caffeinate).", flush=True)
    except Exception:
        proc = None
    try:
        yield
    finally:
        try:
            if sys.platform.startswith("win"):
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            if proc is not None:
                proc.terminate()
        except Exception:
            pass


from .jobs import (
    JOBS,
    analyze,
    apply_long_slide_overlay_job,
    generate_custom_thumbnail_job,
    get_models_status_snapshot,
    process,
    render_more_shorts_job, render_short_only_job,
    run_agent_workflow_job,
    upload_to_youtube_job,
)

_DISCONNECT_ERRORS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)

try:
    from .history import load_jobs_snapshot as _load_jobs_snapshot
    _restored = _load_jobs_snapshot(JOBS)
    if _restored:
        print(f"[Jobs] {_restored} Job(s) aus letztem Lauf wiederhergestellt.", flush=True)
except Exception:
    pass


def _is_disconnect_error(exc):
    return isinstance(exc, _DISCONNECT_ERRORS) or (
        isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054)
    )


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Große Warteschlange: Während paralleler Renders ist die CPU voll,
    # kleine API-Anfragen (Einstellungen speichern) dürfen nicht mit
    # "Failed to fetch" abgewiesen werden, sondern warten kurz.
    request_queue_size = 128

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if exc is not None and _is_disconnect_error(exc):
            # Verbindungsabbrüche bei API-/Upload-Anfragen protokolliert der
            # Request-Wrapper in H._handle_request mit Methode und Pfad.
            return
        if exc is not None:
            log_error(f"Unerwarteter Serverfehler (Client {client_address})", exc=exc)
        super().handle_error(request, client_address)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send_error(self, code, message=None, explain=None):
        self._response_status = code
        super().send_error(code, message, explain)

    def send(self, data, ctype="application/json", status=200, extra_headers=None):
        self._response_status = status
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            headers = dict(extra_headers or {})
            # Status-/API-Antworten nie cachen: Ein alter Zwischenstand im
            # Browser sieht sonst aus wie ein hängender/abgebrochener Job.
            if ("application/json" in ctype or "text/html" in ctype) and "Cache-Control" not in headers:
                headers["Cache-Control"] = "no-store"
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except OSError as exc:
            if not _is_disconnect_error(exc):
                raise

    def _serve_file_with_range(self, file_path, ctype, inline=False):
        file_size = file_path.stat().st_size
        range_header = self.headers.get("Range")
        start, end, status = 0, max(0, file_size - 1), 200
        if range_header and file_size > 0:
            m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not m:
                return self.send(b"Invalid Range", "text/plain", status=416, extra_headers={"Content-Range": f"bytes */{file_size}"})
            start_str, end_str = m.group(1), m.group(2)
            if start_str == "" and end_str == "":
                return self.send(b"Invalid Range", "text/plain", status=416, extra_headers={"Content-Range": f"bytes */{file_size}"})
            if start_str == "":
                suffix_len = int(end_str)
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                start = int(start_str)
                end = int(end_str) if end_str != "" else file_size - 1
            if start >= file_size or start > end:
                return self.send(b"Range Not Satisfiable", "text/plain", status=416, extra_headers={"Content-Range": f"bytes */{file_size}"})
            end = min(end, file_size - 1)
            status = 206

        length = (end - start + 1) if file_size > 0 else 0
        self._response_status = status
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            if not inline and status == 200 and not range_header:
                self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
            self.end_headers()
            with open(file_path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(remaining, 1 << 20))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except OSError as exc:
            if not _is_disconnect_error(exc):
                raise

    def _handle_request(self, handler):
        """Führt einen Request aus und macht Fehler im Terminal/Log sichtbar.

        Vorher war log_message abgeschaltet und Verbindungsabbrüche wurden
        still geschluckt: Im Terminal stand dann gar nichts, während der
        Browser nur „Verbindung verloren“ melden konnte.
        """
        started = time.monotonic()
        self._response_status = None
        method = getattr(self, "command", "?")
        path = urlparse(getattr(self, "path", "") or "").path
        try:
            handler()
        except OSError as exc:
            if _is_disconnect_error(exc):
                # Medien-/Static-Abbrüche (Video spulen, Vorschau schließen)
                # sind normal und würden das Log fluten. API/Upload zählt.
                if method in ("POST", "PUT") or path.startswith(("/api/", "/status/", "/upload/", "/cancel/")):
                    log_error(
                        f"Verbindung vom Browser getrennt bei {method} {path}",
                        detail=(
                            f"{type(exc).__name__}: {exc}\n"
                            f"Client: {self.client_address}\n"
                            f"Dauer bis zum Abbruch: {time.monotonic() - started:.2f}s\n"
                            "Mögliche Ursachen: Tab/Fenster geschlossen, Handy im WLAN weg, "
                            "Browser hat die Anfrage abgebrochen oder der Rechner war stark ausgelastet."
                        ),
                    )
                return
            raise
        except Exception as exc:
            log_path = log_error(f"Serverfehler bei {method} {path} (Client {self.client_address})", exc=exc)
            try:
                self.send(json.dumps({
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "error_log": log_path,
                    "hint": "Details stehen im Terminal und in logs/preachcut-errors.log.",
                }, ensure_ascii=False).encode("utf-8"), status=500)
            except OSError:
                pass
        finally:
            duration = time.monotonic() - started
            status = getattr(self, "_response_status", None)
            # Kein Spam durch Status-Polling alle 900 ms: nur Schreibzugriffe,
            # Fehler und auffällig langsame Antworten ins Terminal.
            if method != "GET" or (status or 0) >= 400 or duration > 2.0:
                print(f"[HTTP] {method} {path} -> {status or '-'} ({duration:.2f}s)", flush=True)

    def do_GET(self):
        self._handle_request(self._do_GET)

    def do_PUT(self):
        self._handle_request(self._do_PUT)

    def do_POST(self):
        self._handle_request(self._do_POST)

    def _do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query or "")
        if path in ("/", "/index.html"):
            return self.send((BASE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/favicon.png" and (BASE / "favicon.png").exists():
            return self.send((BASE / "favicon.png").read_bytes(), "image/png")
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            try:
                target = (STATIC_DIR / rel).resolve()
                target.relative_to(STATIC_DIR.resolve())
            except ValueError:
                return self.send_error(403)
            if target.is_file():
                ctype, _ = mimetypes.guess_type(str(target))
                if target.suffix.lower() == ".woff2":
                    ctype = "font/woff2"
                elif target.suffix.lower() == ".css":
                    ctype = "text/css; charset=utf-8"
                elif target.suffix.lower() == ".js":
                    ctype = "application/javascript; charset=utf-8"
                return self.send(target.read_bytes(), ctype or "application/octet-stream", extra_headers={"Cache-Control": "no-store"})
            return self.send_error(404)
        if path == "/api/ping":
            # Winziger Lebenszeichen-Endpunkt: Die UI prüft damit nach einem
            # Verbindungsabbruch, ob der Server überhaupt noch erreichbar ist.
            return self.send(json.dumps({"ok": True, "server_time": time.time()}).encode())
        if path == "/api/languages":
            return self.send(json.dumps(get_available_languages()).encode())
        if path == "/api/health":
            return self.send(json.dumps(get_missing_files_report(), ensure_ascii=False).encode("utf-8"))
        if path == "/api/models-status":
            return self.send(json.dumps(get_models_status_snapshot(), ensure_ascii=False).encode("utf-8"))
        if path == "/api/library":
            from .library import element_suggestions, list_elements
            return self.send(json.dumps({"ok": True, "elements": list_elements(),
                                         "suggestions": element_suggestions()},
                                        ensure_ascii=False).encode())
        if path.startswith("/brand/"):
            from .config import BRAND_DIR
            target = (BRAND_DIR / Path(path[7:]).name)
            if target.is_file() and target.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                return self._serve_file_with_range(target, mimetypes.guess_type(target.name)[0] or "image/jpeg", inline=True)
            return self.send(b'{"ok":false,"error":"Nicht gefunden"}', status=404)
        if path == "/api/settings":
            return self.send(json.dumps({"settings": get_settings(), "brand": get_brand()}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/mobile-info":
            port = self.server.server_address[1]
            lan_ip = get_lan_ip()
            lan_enabled = bool(get_settings().get("lan_access_enabled", False))
            active_host = self.server.server_address[0]
            return self.send(json.dumps({
                "local_url": f"http://127.0.0.1:{port}",
                "lan_url": f"http://{lan_ip}:{port}",
                "lan_ip": lan_ip,
                "lan_access_enabled": lan_enabled,
                "active_host": active_host,
                "restart_required": lan_enabled != (active_host == "0.0.0.0"),
                "job_running": any(j.get("state") == "run" for j in list(JOBS.values()))
            }, ensure_ascii=False).encode("utf-8"))
        if path == "/api/current-job":
            from .team import check_review_pin
            if not check_review_pin(qs.get("pin", [""])[0]):
                return self.send(json.dumps({"ok": False, "pin_required": True,
                                             "error": "PIN nötig"}, ensure_ascii=False).encode(), status=401)
            # Zuschauer-Modus: der zuletzt gestartete Job (egal von welchem Gerät)
            items = list(JOBS.items())
            if not items:
                return self.send(json.dumps({"ok": True, "job": None}, ensure_ascii=False).encode())
            jid, job = items[-1]
            snapshot = {k: job.get(k) for k in
                        ("state", "pct", "msg", "sid", "kind", "started_at", "files",
                         "thumbnail_variants", "session_plan")}
            snapshot["jid"] = jid
            return self.send(json.dumps({"ok": True, "job": snapshot},
                                        ensure_ascii=False, default=str).encode())
        if path == "/api/qr.svg":
            port = self.server.server_address[1]
            mode = (qs.get("mode", ["auto"])[0] or "auto").lower()
            lan_enabled = bool(get_settings().get("lan_access_enabled", False))
            use_lan = (mode == "lan") or (mode == "auto" and lan_enabled)
            target_url = f"http://{get_lan_ip()}:{port}" if use_lan else f"http://127.0.0.1:{port}"
            if (qs.get("view", [""])[0] or "") == "1":
                target_url += "/?view=1"
            svg = qr_svg.qr_svg(target_url)
            return self.send(svg.encode("utf-8"), "image/svg+xml; charset=utf-8", extra_headers={"Cache-Control": "no-store"})
        if path == "/api/slide-diagnostics":
            return self.send(json.dumps({
                "report": load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}}),
                "weights": load_json_safe(SLIDE_MODEL_FILE, {}),
                "fingerprints_count": len(load_json_safe(SLIDE_FINGERPRINTS_FILE, []))
            }, ensure_ascii=False, indent=2).encode("utf-8"))
        if path.startswith("/status/"):
            jid = path[8:]
            job = JOBS.get(jid)
            if job is None:
                # Häufigste Ursache: Server wurde neu gestartet, Jobs liegen
                # nur im Arbeitsspeicher. Das muss die UI klar sagen können.
                return self.send(json.dumps({
                    "state": "error",
                    "error_code": "job_not_found",
                    "jid": jid,
                    "msg": (
                        f"Job '{jid}' ist dem Server nicht (mehr) bekannt. "
                        "Wahrscheinlich wurde PreachCut zwischenzeitlich neu gestartet "
                        "oder das Terminal-Fenster geschlossen; laufende Jobs liegen nur "
                        "im Arbeitsspeicher und gehen beim Neustart verloren."
                    ),
                }, ensure_ascii=False).encode("utf-8"), status=404)
            # Der Job-Thread mutiert das Dict parallel; beim Serialisieren kann
            # das selten mit RuntimeError knallen. Kurz wiederholen statt die
            # Verbindung abzubrechen (genau das sah aus wie „Server weg“).
            last_exc = None
            for _attempt in range(3):
                try:
                    payload = json.dumps(dict(job), ensure_ascii=False, default=str).encode("utf-8")
                    break
                except (RuntimeError, TypeError, ValueError) as exc:
                    last_exc = exc
                    time.sleep(0.05)
            else:
                raise last_exc
            return self.send(payload)
        if path.startswith("/library/"):
            parts = path.split("/")
            if len(parts) == 4:
                from .library import KINDS, LIBRARY_DIR
                kind, name = parts[2], Path(parts[3]).name
                lib_file = LIBRARY_DIR / kind / name
                if kind in KINDS and lib_file.is_file():
                    return self._serve_file_with_range(lib_file, "image/jpeg", inline=True)
            return self.send_error(404)
        f = OUT / Path(path).name
        if (path.startswith("/output/") or path.startswith("/fertig/")) and f.is_file():
            ctype = "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else ("image/png" if f.suffix.lower() == ".png" else "video/mp4")
            inline = "inline=1" in (parsed.query or "")
            return self._serve_file_with_range(f, ctype, inline=inline)
        self.send_error(404)

    def _receive_upload(self, dest_path, total, label):
        """Schreibt einen Upload und prüft, ob er vollständig angekommen ist.

        Vorher wurde bei einem Verbindungsabbruch mitten im Upload die
        abgeschnittene Datei einfach behalten und mit ok:true geantwortet;
        der Fehler tauchte dann erst viel später und ohne Zusammenhang auf.
        """
        received = 0
        remaining = total
        with open(dest_path, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                f.write(chunk)
                received += len(chunk)
                remaining -= len(chunk)
        if received < total:
            log_error(
                f"Upload unvollständig abgebrochen: {label}",
                detail=(
                    f"Erwartet: {total} Bytes, erhalten: {received} Bytes "
                    f"({(100 * received / total) if total else 0:.1f}%).\n"
                    f"Client: {self.client_address}\n"
                    "Die unvollständige Datei wurde gelöscht. Mögliche Ursachen: "
                    "Tab geschlossen, WLAN-Verbindung weg, Rechner im Ruhezustand "
                    "oder Browser/Netzwerk hat die Verbindung getrennt."
                ),
            )
            try:
                dest_path.unlink(missing_ok=True)
            except OSError:
                pass
            self.send(json.dumps({
                "ok": False,
                "error": f"Upload unvollständig: {received} von {total} Bytes erhalten.",
                "error_log": "logs/preachcut-errors.log",
            }, ensure_ascii=False).encode("utf-8"), status=400)
            return False
        return True

    def _do_PUT(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/drop-file":
            raw_name = self.headers.get("X-Filename", "")
            dest_path, rel_display = resolve_drop_destination(raw_name)
            if not dest_path:
                return self.send(json.dumps({"ok": False, "error": "Ungültiger Dateiname oder Dateityp"}).encode("utf-8"), status=400)
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self.send(b'{"ok":false,"error":"Invalid Content-Length"}', status=400)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if not self._receive_upload(dest_path, n, f"Vorlage {rel_display}"):
                return
            return self.send(json.dumps({"ok": True, "saved_as": rel_display}, ensure_ascii=False).encode("utf-8"))
        parts = parsed.path.split("/", 3)
        if len(parts) != 4 or parts[1] != "upload" or not parts[2] or not parts[3]:
            return self.send(b'{"ok":false,"error":"Invalid upload path"}', status=400)
        _, _, sid, name = parts
        clean = lambda x: re.sub(r"[^\w.\-]", "_", Path(x).name)
        d = WORK / clean(sid); d.mkdir(parents=True, exist_ok=True)
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send(b'{"ok":false,"error":"Invalid Content-Length"}', status=400)
        if not self._receive_upload(d / clean(name), n, f"Video-Upload {clean(sid)}/{clean(name)}"):
            return
        self.send(b'{"ok":true}')

    def _do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/cancel/"):
            jid = path[8:]
            if jid in JOBS: JOBS[jid]["state"] = "cancelled"
            return self.send(b'{"ok":true}')
        try:
            raw_len = int(self.headers.get("Content-Length", "0"))
            p = json.loads(self.rfile.read(raw_len).decode("utf-8")) if raw_len > 0 else {}
        except (ValueError, UnicodeDecodeError):
            return self.send(b'{"ok":false,"error":"Invalid JSON"}', status=400)
        if path == "/api/generate-missing":
            return self.send(json.dumps({"ok": True, "created": generate_missing_files(p.get("ids"))}).encode())
        if path == "/api/settings":
            return self.send(json.dumps({"ok": True, "settings": save_settings(p.get("settings") or p)}).encode())
        if path == "/api/branding-detect":
            from .branding import detect_branding
            try:
                result = detect_branding(
                    website=(p.get("website") or "").strip(),
                    instagram=(p.get("instagram") or "").strip(),
                    reference_files=p.get("reference_files") or [])
                return self.send(json.dumps({"ok": True, "detected": result}, ensure_ascii=False).encode())
            except ValueError as exc:
                return self.send(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(), status=400)
        if path == "/api/branding-apply":
            from .branding import apply_branding
            brand = apply_branding(p.get("proposal") or {}, p.get("detected") or {})
            return self.send(json.dumps({"ok": True, "brand": brand}, ensure_ascii=False).encode())
        if path.startswith("/api/library-"):
            from . import library as element_library
            try:
                if path == "/api/library-save-current":
                    result = element_library.save_current_elements(
                        p.get("sid") or "", p.get("selected_thumbnail") or "")
                    return self.send(json.dumps({"ok": True, **result,
                                                 "elements": element_library.list_elements()},
                                                ensure_ascii=False).encode())
                if path == "/api/library-save-branding":
                    item = element_library.save_branding_proposal(
                        p.get("proposal") or {}, p.get("detected") or {})
                    return self.send(json.dumps({"ok": True, "saved": item,
                                                 "elements": element_library.list_elements()},
                                                ensure_ascii=False).encode())
                if path == "/api/library-set-active":
                    elements = element_library.set_active(p.get("kind") or "", p.get("id"))
                    return self.send(json.dumps({"ok": True, "elements": elements,
                                                 "suggestions": element_library.element_suggestions()},
                                                ensure_ascii=False).encode())
                if path == "/api/library-delete":
                    elements = element_library.delete_element(p.get("id") or "")
                    return self.send(json.dumps({"ok": True, "elements": elements,
                                                 "suggestions": element_library.element_suggestions()},
                                                ensure_ascii=False).encode())
            except ValueError as exc:
                return self.send(json.dumps({"ok": False, "error": str(exc)},
                                            ensure_ascii=False).encode(), status=400)
            return self.send(b'{"ok":false,"error":"Unknown endpoint"}', status=404)
        if path == "/api/preflight":
            sid = str(p.get("sid") or "")
            session_dir = WORK / sid
            videos = list(session_dir.glob("video.*")) if sid and session_dir.exists() else []
            if not videos:
                return self.send(b'{"ok":false,"error":"Kein Video in dieser Session gefunden. Bitte zuerst hochladen."}', status=404)
            from .analysis import run_preflight_check
            return self.send(json.dumps({"ok": True, "checks": run_preflight_check(videos[0])},
                                        ensure_ascii=False).encode())
        if path == "/api/thumbnail-placeholder":
            ph = p.get("placeholder")
            if ph is not None:
                try:
                    ph = {k: max(0.0, min(1.0, float(ph[k]))) for k in ("x", "y", "w", "h")}
                    ph["scale"] = max(0.6, min(1.8, float(ph.get("scale", 1.0))))
                    ph["cutout"] = bool(ph.get("cutout", True))
                except Exception:
                    return self.send(b'{"ok":false,"error":"Ungueltiger Platzhalter"}', status=400)
            brand = get_brand()
            brand["thumbnail_placeholder"] = ph
            return self.send(json.dumps({"ok": True, "brand": save_brand(brand)}, ensure_ascii=False).encode())
        if path == "/api/transcript":
            from .textquality import get_transcript, title_variants
            sid = str(p.get("sid") or "")
            return self.send(json.dumps({"ok": True, **get_transcript(sid),
                                         "titles": title_variants(sid)}, ensure_ascii=False).encode())
        if path == "/api/transcript-correct":
            from .textquality import apply_corrections
            result = apply_corrections(str(p.get("sid") or ""), p.get("corrections") or [])
            return self.send(json.dumps({"ok": True, "changed_words": result["changed_words"]}, ensure_ascii=False).encode())
        if path == "/api/history":
            from .history import list_sessions
            return self.send(json.dumps({"ok": True, "sessions": list_sessions()}, ensure_ascii=False).encode())
        if path == "/api/history-open":
            from .config import load_session_plan
            sid = re.sub(r"[^\w\-]", "_", str(p.get("sid") or ""))
            return self.send(json.dumps({"ok": True, "sid": sid, "plan": load_session_plan(sid)}, ensure_ascii=False).encode())
        if path == "/api/restart-session":
            # Neustart = Sitzung abschließen: keine offenen Aufgaben mehr,
            # Ergebnisse bleiben über Verlauf/output erreichbar.
            for job in JOBS.values():
                if job.get("state") == "run":
                    job["state"] = "cancelled"
                    job["msg"] = "Durch Neustart abgeschlossen."
            JOBS.clear()
            try:
                from .history import save_jobs_snapshot
                save_jobs_snapshot(JOBS)
            except Exception:
                pass
            print("[Job] Sitzung durch Neustart abgeschlossen – keine offenen Aufgaben.", flush=True)
            return self.send(b'{"ok":true}')
        if path == "/api/team":
            from .team import add_profile, apply_profile, create_profile_from_face, delete_profile, detect_speaker, set_profile_photo, set_review_pin, team_status
            try:
                action = p.get("action", "status")
                if action == "add":
                    result = add_profile(p.get("name"), p.get("dictionary"))
                elif action == "delete":
                    result = delete_profile(p.get("name"))
                elif action == "apply":
                    result = apply_profile(p.get("name"))
                elif action == "detect":
                    result = detect_speaker(p.get("sid") or "")
                elif action == "create_from_face":
                    result = create_profile_from_face(p.get("sid") or "", p.get("name"))
                elif action == "photo":
                    result = set_profile_photo(p.get("name"), p.get("data_url"))
                elif action == "set_pin":
                    result = set_review_pin(p.get("pin"))
                else:
                    result = team_status()
                return self.send(json.dumps({"ok": True, **result}, ensure_ascii=False).encode())
            except Exception as e:
                return self.send(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode(), status=400)
        if path == "/api/backup-export":
            from .history import export_backup
            return self.send(json.dumps({"ok": True, "backup": export_backup(bool(p.get("include_tokens")))}, ensure_ascii=False).encode())
        if path == "/api/backup-import":
            from .history import import_backup
            try:
                import_backup(p.get("backup") or {})
                return self.send(b'{"ok":true}')
            except Exception as exc:
                return self.send(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(), status=400)
        if path == "/api/social-settings":
            from .social import save_social, social_status
            if p:
                return self.send(json.dumps({"ok": True, "social": save_social(p)}, ensure_ascii=False).encode())
            return self.send(json.dumps({"ok": True, "social": social_status()}, ensure_ascii=False).encode())
        if path == "/api/publish-social":
            from .config import load_session_plan
            from .social import build_caption, publish_instagram_reel, publish_tiktok_video
            plan = load_session_plan(str(p.get("sid") or "")) or {}
            platform = str(p.get("platform") or "")
            try:
                if platform == "instagram":
                    result = publish_instagram_reel(str(p.get("public_url") or ""), build_caption(plan, "instagram"))
                elif platform == "tiktok":
                    shorts = plan.get("rendered_shorts") or []
                    if not shorts:
                        raise ValueError("Kein gerenderter Short gefunden.")
                    result = publish_tiktok_video(OUT / shorts[0]["file"], build_caption(plan, "tiktok"),
                                                  privacy=str(p.get("privacy") or "SELF_ONLY"))
                else:
                    raise ValueError("Unbekannte Plattform.")
                return self.send(json.dumps({"ok": True, "result": result}, ensure_ascii=False).encode())
            except Exception as exc:
                return self.send(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(), status=400)
        if path == "/api/podcast-export":
            from .config import load_session_plan
            from .rendering import get_ffmpeg
            from .social import export_podcast_episode
            plan = load_session_plan(str(p.get("sid") or "")) or {}
            try:
                result = export_podcast_episode(plan, get_ffmpeg())
                return self.send(json.dumps({"ok": True, "result": result}, ensure_ascii=False).encode())
            except Exception as exc:
                return self.send(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(), status=400)
        if path == "/api/social-caption":
            from .config import load_session_plan
            from .social import build_caption
            plan = load_session_plan(str(p.get("sid") or "")) or {}
            return self.send(json.dumps({"ok": True,
                "instagram": build_caption(plan, "instagram"),
                "tiktok": build_caption(plan, "tiktok")}, ensure_ascii=False).encode())
        if path == "/api/brand-links":
            brand = get_brand()
            for key in ("youtube_url", "website_url", "instagram_url"):
                if key in p:
                    brand[key] = str(p.get(key) or "").strip()
            return self.send(json.dumps({"ok": True, "brand": save_brand(brand)}, ensure_ascii=False).encode())
        if path == "/api/brand":
            return self.send(json.dumps({"ok": True, "brand": save_brand(p.get("brand") or p)}).encode())
        if path == "/api/network-mode":
            # Wichtig: Das Umschalten ändert nur die gespeicherte Einstellung.
            # Die Bind-Adresse (127.0.0.1 vs. 0.0.0.0) wechselt erst beim
            # Neustart. Während ein Job läuft, wird das Umschalten abgelehnt,
            # damit niemand dem Hinweis folgt und mitten im Lauf neu startet –
            # das würde den Job (nur im Arbeitsspeicher) abbrechen.
            if any(j.get("state") == "run" for j in list(JOBS.values())):
                return self.send(json.dumps({
                    "ok": False, "error_code": "job_running",
                    "error": "Während ein Lauf aktiv ist, kann der Heimnetz-Zugriff nicht umgeschaltet werden. Bitte warten, bis der Agent fertig ist – ein Neustart würde den laufenden Job abbrechen."
                }, ensure_ascii=False).encode(), status=409)
            enabled = bool(p.get("lan_access_enabled", False))
            save_settings({"lan_access_enabled": enabled})
            active_host = self.server.server_address[0]
            port = self.server.server_address[1]
            return self.send(json.dumps({
                "ok": True, "lan_access_enabled": enabled, "active_host": active_host,
                "restart_required": enabled != (active_host == "0.0.0.0"),
                "local_url": f"http://127.0.0.1:{port}",
                "lan_url": f"http://{get_lan_ip()}:{port}",
                "job_running": False
            }, ensure_ascii=False).encode())
        if path == "/api/split-verse":
            parts = split_scripture_for_short(p.get("ref", "Bibelstelle"), p.get("text", ""), p.get("start_sec", 0.0), p.get("end_sec", 20.0), int(p.get("max_chars", 115)))
            return self.send(json.dumps({"ok": True, "parts": parts}).encode())
        p["sid"] = re.sub(r"[^\w\-]", "_", p.get("sid", "default"))
        ui_lang = p.get("ui_lang", "de")
        targets = {
            "/agent-run": (run_agent_workflow_job, "agent_running"),
            "/render-short-only": (render_short_only_job, "rendering_short"),
            "/render-long-slide-overlay": (apply_long_slide_overlay_job, "rendering_split"),
            "/thumbnail-generate": (generate_custom_thumbnail_job, "thumb_building"),
            "/youtube-upload": (upload_to_youtube_job, "yt_connecting"),
            "/analyze": (analyze, "loading_model"),
            "/process": (process, "starting_render"),
            "/more-shorts": (render_more_shorts_job, "rendering_short"),
        }
        if path not in targets:
            return self.send(b'{"ok":false,"error":"Unknown endpoint"}', status=404)
        fn, msg_key = targets[path]
        jid = p.get("jid") or (p["sid"] + "_job")
        p["jid"] = jid
        JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, msg_key, lang=p.get("language", "de").upper()), "files": [], "refs": [], "sid": p.get("sid"), "kind": path, "started_at": time.time()}

        def _run_job():
            job_started = time.monotonic()
            print(f"[Job] Start: {jid} ({path})", flush=True)
            try:
                with _prevent_sleep():
                    fn(p)
            except Exception as exc:
                # Die Job-Funktionen fangen ihre Fehler selbst; hier landet nur,
                # was bisher still im Thread gestorben wäre.
                log_path = log_error(f"Unerwarteter Fehler im Job {jid} ({path})", exc=exc)
                job = JOBS.get(jid)
                if job is not None and job.get("state") != "cancelled":
                    job.update(state="error", msg=f"{type(exc).__name__}: {exc}", error_log=log_path)
            finally:
                try:
                    from .history import save_jobs_snapshot
                    save_jobs_snapshot(JOBS)
                except Exception:
                    pass
                job = JOBS.get(jid) or {}
                print(
                    f"[Job] Ende: {jid} -> {job.get('state', '?')} "
                    f"({job.get('pct', '?')}%, {time.monotonic() - job_started:.1f}s)",
                    flush=True,
                )

        try:
            from .history import save_jobs_snapshot
            save_jobs_snapshot(JOBS)
        except Exception:
            pass
        threading.Thread(target=_run_job, daemon=True).start()
        self.send(b'{"ok":true}')
