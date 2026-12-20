"""Quiet local HTTP server with HTTP Range streaming, offline assets, QR endpoint, and REST API."""

import json
import mimetypes
import re
import sys
import threading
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
    resolve_drop_destination,
    save_brand,
    save_settings,
)
from .jobs import (
    JOBS,
    analyze,
    apply_long_slide_overlay_job,
    generate_custom_thumbnail_job,
    get_models_status_snapshot,
    process,
    render_short_only_job,
    run_agent_workflow_job,
    upload_to_youtube_job,
)

_DISCONNECT_ERRORS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)


def _is_disconnect_error(exc):
    return isinstance(exc, _DISCONNECT_ERRORS) or (
        isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054)
    )


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if exc is not None and _is_disconnect_error(exc):
            return
        super().handle_error(request, client_address)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, data, ctype="application/json", status=200, extra_headers=None):
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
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

    def do_GET(self):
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
                return self.send(target.read_bytes(), ctype or "application/octet-stream", extra_headers={"Cache-Control": "public, max-age=3600"})
            return self.send_error(404)
        if path == "/api/languages":
            return self.send(json.dumps(get_available_languages()).encode())
        if path == "/api/health":
            return self.send(json.dumps(get_missing_files_report(), ensure_ascii=False).encode("utf-8"))
        if path == "/api/models-status":
            return self.send(json.dumps(get_models_status_snapshot(), ensure_ascii=False).encode("utf-8"))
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
                "restart_required": lan_enabled != (active_host == "0.0.0.0")
            }, ensure_ascii=False).encode("utf-8"))
        if path == "/api/qr.svg":
            port = self.server.server_address[1]
            mode = (qs.get("mode", ["auto"])[0] or "auto").lower()
            lan_enabled = bool(get_settings().get("lan_access_enabled", False))
            use_lan = (mode == "lan") or (mode == "auto" and lan_enabled)
            target_url = f"http://{get_lan_ip()}:{port}" if use_lan else f"http://127.0.0.1:{port}"
            svg = qr_svg.qr_svg(target_url)
            return self.send(svg.encode("utf-8"), "image/svg+xml; charset=utf-8", extra_headers={"Cache-Control": "no-store"})
        if path == "/api/slide-diagnostics":
            return self.send(json.dumps({
                "report": load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}}),
                "weights": load_json_safe(SLIDE_MODEL_FILE, {}),
                "fingerprints_count": len(load_json_safe(SLIDE_FINGERPRINTS_FILE, []))
            }, ensure_ascii=False, indent=2).encode("utf-8"))
        if path.startswith("/status/"):
            return self.send(json.dumps(JOBS.get(path[8:], {"state": "error", "msg": "Unknown"})).encode())
        f = OUT / Path(path).name
        if (path.startswith("/output/") or path.startswith("/fertig/")) and f.is_file():
            ctype = "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else ("image/png" if f.suffix.lower() == ".png" else "video/mp4")
            inline = "inline=1" in (parsed.query or "")
            return self._serve_file_with_range(f, ctype, inline=inline)
        self.send_error(404)

    def do_PUT(self):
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
            with open(dest_path, "wb") as f:
                while n > 0:
                    c = self.rfile.read(min(n, 1 << 20))
                    if not c: break
                    f.write(c); n -= len(c)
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
        with open(d / clean(name), "wb") as f:
            while n > 0:
                c = self.rfile.read(min(n, 1 << 20))
                if not c: break
                f.write(c); n -= len(c)
        self.send(b'{"ok":true}')

    def do_POST(self):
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
        if path == "/api/brand":
            return self.send(json.dumps({"ok": True, "brand": save_brand(p.get("brand") or p)}).encode())
        if path == "/api/network-mode":
            enabled = bool(p.get("lan_access_enabled", False))
            save_settings({"lan_access_enabled": enabled})
            active_host = self.server.server_address[0]
            return self.send(json.dumps({"ok": True, "lan_access_enabled": enabled, "active_host": active_host, "restart_required": enabled != (active_host == "0.0.0.0")}).encode())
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
        }
        if path not in targets:
            return self.send(b'{"ok":false,"error":"Unknown endpoint"}', status=404)
        fn, msg_key = targets[path]
        jid = p.get("jid") or (p["sid"] + "_job")
        p["jid"] = jid
        JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, msg_key, lang=p.get("language", "de").upper()), "files": [], "refs": []}
        threading.Thread(target=fn, args=(p,), daemon=True).start()
        self.send(b'{"ok":true}')
