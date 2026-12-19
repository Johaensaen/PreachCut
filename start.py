#!/usr/bin/env python3
import inspect
import json
import math
import os
import re
import shutil
import smtplib
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
SETUP_DIR = BASE / "setup"
CONFIG_DIR = BASE / "config"
BRAND_DIR = BASE / "brand"
VENV, WORK, OUT = BASE / ".venv", BASE / "work", BASE / "output"
LANG_DIR = BASE / "languages"
DEFAULT_PORT = 8766
JOBS, FF = {}, "ffmpeg"

SETTINGS_FILE = CONFIG_DIR / "settings.json"
SECRETS_FILE = CONFIG_DIR / "secrets.local.json"
BRAND_FILE = BRAND_DIR / "brand.json"

SLIDE_FEEDBACK_FILE = CONFIG_DIR / "slide_feedback.jsonl"
SLIDE_MODEL_FILE = CONFIG_DIR / "slide_detector_weights.json"
SLIDE_FINGERPRINTS_FILE = CONFIG_DIR / "slide_fingerprints.json"
SLIDE_DIAG_REPORT_FILE = CONFIG_DIR / "slide_diagnostic_report.json"

YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
YT_CLIENT_SECRET = SETUP_DIR / "client_secret.json"
YT_TOKEN_FILE = SETUP_DIR / "youtube_token.json"
REQUIREMENTS_FILE = SETUP_DIR / "requirements.txt"

DEFAULT_BRAND = {
    "church_name": "Meine Gemeinde",
    "website_url": "",
    "instagram_url": "",
    "logo_file": "",
    "colors": {
        "primary": "#4F46E5",
        "secondary": "#0EA5E9",
        "short_bg": "#0F172A",
        "short_fg": "#F8FAFC"
    },
    "typography": {
        "font_mode": "open_source",
        "font_family": "Inter",
        "custom_font_file": ""
    },
    "short_overlay": {
        "enabled_when_slide_in_source": True,
        "max_chars_per_part": 115
    }
}

DEFAULT_SETTINGS = {
    "work_mode": "agent",
    "agent_pause_for_checkpoints": True,
    "onboarding_completed": False,
    "notifications": {
        "email_enabled": False,
        "email_to": "",
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_user": "",
        "smtp_use_tls": True,
        "browser_enabled": True
    }
}

DEFAULT_REQUIREMENTS = """numpy<2
imageio-ffmpeg
faster-whisper>=1.1.0
av>=13,<16
gpt4all
opencv-python-headless
pillow
python-docx
pypdf
google-api-python-client
google-auth-oauthlib
google-auth-httplib2
"""

DEFAULT_DE_LANG = {
    "language_code": "de",
    "name": "Deutsch",
    "whisper_language": "de",
    "hint": "Predigt mit Bibelstellen: 1. Mose 1, Psalm 23, Jesaja 53, Matthäus 5, Johannes 3,16, Römer 8,28, Offenbarung.",
    "single_books": {
        "genesis": "1. Mose",
        "exodus": "2. Mose",
        "psalm": "Psalm",
        "psalmen": "Psalm",
        "jesaja": "Jesaja",
        "matthäus": "Matthäus",
        "markus": "Markus",
        "lukas": "Lukas",
        "johannes": "Johannes",
        "apostelgeschichte": "Apostelgeschichte",
        "römer": "Römer",
        "korinther": "Korinther",
        "galater": "Galater",
        "epheser": "Epheser",
        "philipper": "Philipper",
        "kolosser": "Kolosser",
        "offenbarung": "Offenbarung"
    },
    "numbered_books": {},
    "ordinals": {},
    "units": {},
    "tens": {}
}

BACKEND_MSGS = {
    "de": {
        "loading_prev": "Lade vorherige Transkription...",
        "loading_model": "Lade KI-Modell (Sprache: {lang})...",
        "detecting": "Erkenne Bibelverse & Merksätze... {min} / {total} Min.",
        "done": "Fertig.",
        "cancelled": "Vorgang abgebrochen.",
        "starting_render": "Starte Videoschnitt...",
        "rendering_split": "Rendere 16:9 Langversion...",
        "conv_intro": "Konvertiere Intro",
        "conv_outro": "Konvertiere Outro",
        "concat": "Füge Intro, Predigt & Outro zusammen",
        "rendering_short": "Rendere 9:16 Short...",
        "extracting_thumb": "Suche beste Thumbnail-Szene...",
        "thumb_building": "Erstelle Thumbnail aus Vorlage & Rednerbild...",
        "thumb_done": "Thumbnail erstellt.",
        "agent_running": "Agent startet Analyse & Workflow...",
        "agent_done": "Agenten-Lauf abgeschlossen.",
        "yt_connecting": "Verbinde mit YouTube...",
        "yt_uploading": "Lade Video auf YouTube hoch...",
        "yt_thumb": "Setze YouTube-Thumbnail...",
        "yt_done": "YouTube-Upload abgeschlossen!"
    },
    "en": {
        "loading_prev": "Loading previous transcription...",
        "loading_model": "Loading AI model (Language: {lang})...",
        "detecting": "Detecting references & keywords... {min} / {total} min.",
        "done": "Done.",
        "cancelled": "Process cancelled.",
        "starting_render": "Starting video rendering...",
        "rendering_split": "Rendering 16:9 long version...",
        "conv_intro": "Converting Intro",
        "conv_outro": "Converting Outro",
        "concat": "Concatenating Intro, Sermon & Outro",
        "rendering_short": "Rendering 9:16 Short...",
        "extracting_thumb": "Finding best thumbnail scene...",
        "thumb_building": "Generating thumbnail from template & speaker frame...",
        "thumb_done": "Thumbnail generated.",
        "agent_running": "Agent starting analysis & workflow...",
        "agent_done": "Agent run complete.",
        "yt_connecting": "Connecting to YouTube...",
        "yt_uploading": "Uploading video to YouTube...",
        "yt_thumb": "Setting YouTube thumbnail...",
        "yt_done": "YouTube upload complete!"
    }
}


def check_whisper_av_compatibility():
    try:
        import av
        import faster_whisper  # noqa: F401

        ver_str = str(getattr(av, "__version__", "0"))
        parts = [int(x) for x in ver_str.split(".")[:2] if x.isdigit()]
        major = parts[0] if parts else 0
        if not (13 <= major < 16):
            raise RuntimeError(
                f"Inkompatible PyAV-Version ({ver_str}) erkannt. "
                "Bitte PreachCut über Start.bat neu starten, damit av>=13,<16 installiert wird."
            )
    except ImportError as e:
        raise RuntimeError(f"Whisper-Abhängigkeit fehlt: {e}") from e


def resolve_ffmpeg():
    try:
        import imageio_ffmpeg
        ff_path = imageio_ffmpeg.get_ffmpeg_exe()
        if ff_path and Path(ff_path).exists():
            return ff_path
    except Exception:
        pass

    found = shutil.which("ffmpeg")
    if found:
        return found

    if os.name == "nt":
        candidates = [Path(r"C:\ffmpeg\bin\ffmpeg.exe")]
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
            if winget_pkgs.exists():
                candidates.extend(winget_pkgs.rglob("ffmpeg.exe"))
        for cand in candidates:
            if cand.exists():
                return str(cand)

    return "ffmpeg"


def ensure_dirs():
    for folder in (SETUP_DIR, CONFIG_DIR, BRAND_DIR, WORK, OUT, LANG_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_FILE.exists():
        SETTINGS_FILE.write_text(json.dumps(DEFAULT_SETTINGS, ensure_ascii=False, indent=2), encoding="utf-8")
    if not BRAND_FILE.exists():
        BRAND_FILE.write_text(json.dumps(DEFAULT_BRAND, ensure_ascii=False, indent=2), encoding="utf-8")


def deep_merge(base_dict, override_dict):
    result = dict(base_dict)
    for k, v in (override_dict or {}).items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_json_safe(path, fallback):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return json.loads(json.dumps(fallback))


def get_settings():
    return deep_merge(DEFAULT_SETTINGS, load_json_safe(SETTINGS_FILE, {}))


def save_settings(incoming):
    ensure_dirs()
    current = get_settings()
    if "smtp_password" in incoming:
        secrets = load_json_safe(SECRETS_FILE, {})
        if incoming["smtp_password"]:
            secrets["smtp_password"] = incoming["smtp_password"]
        SECRETS_FILE.write_text(json.dumps(secrets, ensure_ascii=False, indent=2), encoding="utf-8")
    clean_incoming = {k: v for k, v in (incoming or {}).items() if k != "smtp_password"}
    merged = deep_merge(current, clean_incoming)
    SETTINGS_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def get_brand():
    return deep_merge(DEFAULT_BRAND, load_json_safe(BRAND_FILE, {}))


def save_brand(incoming):
    ensure_dirs()
    merged = deep_merge(get_brand(), incoming or {})
    BRAND_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def suggest_brand_from_links(website_url="", instagram_url=""):
    text = f"{website_url} {instagram_url}".lower()
    name_guess = "Gemeinde"
    for candidate in (website_url, instagram_url):
        m = re.search(r"(?:https?://)?(?:www\.)?(?:instagram\.com/)?([^/?#]+)", candidate or "")
        if m:
            raw = m.group(1).split(".")[0]
            cleaned = re.sub(r"[^a-zA-Z0-9äöüÄÖÜß]+", " ", raw).strip()
            if cleaned and cleaned.lower() not in ("instagram", "www", "http", "https"):
                name_guess = cleaned.title()
                break

    if "hoffnung" in text or "hope" in text:
        palette = {"primary": "#0284C7", "secondary": "#38BDF8", "short_bg": "#082F49", "short_fg": "#F0F9FF"}
    elif "gnade" in text or "grace" in text:
        palette = {"primary": "#4F46E5", "secondary": "#818CF8", "short_bg": "#1E1B4B", "short_fg": "#EEF2FF"}
    else:
        palette = {"primary": "#0D9488", "secondary": "#2DD4BF", "short_bg": "#0F172A", "short_fg": "#F8FAFC"}

    return {
        "church_name": name_guess,
        "website_url": website_url.strip(),
        "instagram_url": instagram_url.strip(),
        "colors": palette,
        "typography": {"font_mode": "open_source", "font_family": "Inter", "custom_font_file": ""}
    }


def get_msg(ui_lang, key, **kwargs):
    lang_dict = BACKEND_MSGS.get(ui_lang, BACKEND_MSGS["de"])
    msg_template = lang_dict.get(key, BACKEND_MSGS["de"].get(key, key))
    return msg_template.format(**kwargs)


def get_missing_files_report():
    missing = []
    if not YT_CLIENT_SECRET.exists():
        missing.append({
            "id": "client_secret",
            "name": "client_secret.json",
            "target_display": "setup / client_secret.json",
            "can_generate": False,
            "google_url": "https://console.cloud.google.com/apis/credentials",
            "desc_de": "Wird für den direkten YouTube-Upload benötigt.",
            "desc_en": "Required for direct YouTube uploads."
        })
    if not REQUIREMENTS_FILE.exists():
        missing.append({
            "id": "requirements",
            "name": "requirements.txt",
            "target_display": "setup / requirements.txt",
            "can_generate": True,
            "google_url": None,
            "desc_de": "Liste der benötigten Python-Pakete.",
            "desc_en": "List of Python dependencies."
        })
    de_lang_path = LANG_DIR / "de.json"
    if not de_lang_path.exists():
        missing.append({
            "id": "lang_de",
            "name": "de.json",
            "target_display": "languages / de.json",
            "can_generate": True,
            "google_url": None,
            "desc_de": "Sprach- und Bibelstellen-Konfiguration für deutsche Predigten.",
            "desc_en": "Language and scripture configuration for German sermons."
        })
    return {
        "ok": len(missing) == 0,
        "token_exists": YT_TOKEN_FILE.exists(),
        "missing": missing
    }


def generate_missing_files(file_ids=None):
    ensure_dirs()
    created = []
    wanted = set(file_ids) if file_ids else None

    def should_create(item_id):
        return wanted is None or item_id in wanted

    if should_create("requirements") and not REQUIREMENTS_FILE.exists():
        REQUIREMENTS_FILE.write_text(DEFAULT_REQUIREMENTS, encoding="utf-8")
        created.append("setup/requirements.txt")
    if should_create("lang_de"):
        de_lang_path = LANG_DIR / "de.json"
        if not de_lang_path.exists():
            de_lang_path.write_text(json.dumps(DEFAULT_DE_LANG, ensure_ascii=False, indent=2), encoding="utf-8")
            created.append("languages/de.json")
    return created


def resolve_drop_destination(filename):
    ensure_dirs()
    safe_name = Path(filename or "").name
    lower = safe_name.lower()
    if not safe_name:
        return None, None
    if "client_secret" in lower and lower.endswith(".json"):
        return SETUP_DIR / "client_secret.json", "setup/client_secret.json"
    if lower == "youtube_token.json":
        return SETUP_DIR / "youtube_token.json", "setup/youtube_token.json"
    if lower == "requirements.txt":
        return SETUP_DIR / "requirements.txt", "setup/requirements.txt"
    if lower.startswith("logo") and lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        ext = Path(safe_name).suffix.lower()
        target = BRAND_DIR / f"logo{ext}"
        b = get_brand()
        b["logo_file"] = f"brand/logo{ext}"
        save_brand(b)
        return target, f"brand/logo{ext}"
    if lower.endswith((".ttf", ".otf")):
        font_dir = BRAND_DIR / "fonts"
        font_dir.mkdir(parents=True, exist_ok=True)
        target = font_dir / safe_name
        b = get_brand()
        b["typography"]["font_mode"] = "custom"
        b["typography"]["custom_font_file"] = f"brand/fonts/{safe_name}"
        save_brand(b)
        return target, f"brand/fonts/{safe_name}"
    if lower.endswith(".json") and len(safe_name) <= 32 and re.match(r"^[a-zA-Z0-9_\-]+\.json$", safe_name):
        return LANG_DIR / safe_name, f"languages/{safe_name}"
    return None, None


def send_completion_email(subject, body_text):
    settings = get_settings()
    notif = settings.get("notifications", {})
    if not notif.get("email_enabled"):
        return {"sent": False, "reason": "email_disabled"}
    to_addr = (notif.get("email_to") or "").strip()
    host = (notif.get("smtp_host") or "").strip()
    port = int(notif.get("smtp_port") or 587)
    user = (notif.get("smtp_user") or "").strip()
    secrets = load_json_safe(SECRETS_FILE, {})
    password = secrets.get("smtp_password", "")
    if not to_addr or not host:
        return {"sent": False, "reason": "missing_smtp_config"}
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user or to_addr
    msg["To"] = to_addr
    msg.set_content(body_text)
    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if notif.get("smtp_use_tls", True):
                server.starttls()
            if user and password:
                server.login(user, password)
            server.send_message(msg)
        return {"sent": True}
    except Exception as e:
        print(f"[WARN] Email notification failed: {e}")
        return {"sent": False, "reason": str(e)}


def find_exact_split_timestamp(word_objs, start_sec, end_sec, part1_txt, default_mid_sec):
    if not word_objs:
        return default_mid_sec
    window_words = [
        w for w in word_objs
        if float(w.get("start", 0.0)) >= (start_sec - 1.0) and float(w.get("end", 0.0)) <= (end_sec + 2.0)
    ]
    if len(window_words) < 4:
        return default_mid_sec
    last_tokens = [re.sub(r"[^\w]", "", tok.lower()) for tok in part1_txt.split()[-3:] if tok]
    if not last_tokens:
        return default_mid_sec
    target_tok = last_tokens[-1]
    best_end = None
    best_dist = 9999.0
    for w in window_words:
        cleaned_w = re.sub(r"[^\w]", "", str(w.get("word", "")).lower())
        if cleaned_w == target_tok:
            w_end = float(w.get("end", default_mid_sec))
            dist = abs(w_end - default_mid_sec)
            if dist < best_dist:
                best_dist = dist
                best_end = w_end
    if best_end is not None and (start_sec + 1.5) < best_end < (end_sec - 1.5):
        return round(best_end, 1)
    return default_mid_sec


def split_scripture_for_short(ref_label, text, start_sec, end_sec, max_chars=115, word_objs=None):
    clean_ref = (ref_label or "Bibelstelle").strip()
    clean_txt = " ".join((text or "").split()).strip()
    start_f = round(float(start_sec or 0.0), 1)
    end_f = round(float(end_sec or (start_f + 20.0)), 1)
    if not clean_txt:
        return [{"part_label": clean_ref, "start_sec": start_f, "end_sec": end_f, "text": clean_ref}]
    if len(clean_txt) <= max_chars:
        return [{"part_label": clean_ref, "start_sec": start_f, "end_sec": end_f, "text": clean_txt}]
    mid_candidates = [m.end() for m in re.finditer(r"[.;!?]\s+|[,;–—]\s+", clean_txt)]
    center = len(clean_txt) // 2
    if mid_candidates:
        split_idx = min(mid_candidates, key=lambda idx: abs(idx - center))
    else:
        space_idx = clean_txt.rfind(" ", 0, center)
        split_idx = space_idx if space_idx > 15 else center
    part1_txt = clean_txt[:split_idx].strip()
    part2_txt = clean_txt[split_idx:].strip()
    if not part1_txt or not part2_txt:
        return [{"part_label": clean_ref, "start_sec": start_f, "end_sec": end_f, "text": clean_txt}]
    dur = max(2.0, end_f - start_f)
    ratio = len(part1_txt) / max(1, len(part1_txt) + len(part2_txt))
    linear_mid = round(start_f + dur * ratio, 1)
    mid_sec = find_exact_split_timestamp(word_objs, start_f, end_f, part1_txt, linear_mid)
    return [
        {"part_label": f"{clean_ref}a", "start_sec": start_f, "end_sec": mid_sec, "text": part1_txt},
        {"part_label": f"{clean_ref}b", "start_sec": mid_sec, "end_sec": round(start_f + dur, 1), "text": part2_txt}
    ]


def get_session_plan_path(sid):
    clean_sid = re.sub(r"[^\w\-]", "_", sid or "default")
    d = WORK / clean_sid
    d.mkdir(parents=True, exist_ok=True)
    return d / "session_plan.json"


def load_session_plan(sid):
    p = get_session_plan_path(sid)
    return load_json_safe(p, {
        "session_id": sid,
        "trim": {"start_sec": 0.0, "end_sec": None, "source": "manual"},
        "segments": [],
        "short_candidates": [],
        "long_slide_overlays": [],
        "slides_check": {"slides_detected": False, "needs_slide_intervention": False, "notice": ""},
        "youtube": {
            "title": "",
            "title_suggestions": [],
            "description_prompt": "",
            "custom_addition": "",
            "description": ""
        }
    })


def save_session_plan(sid, plan):
    p = get_session_plan_path(sid)
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan


def is_port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def kill_process_on_port(port):
    try:
        if os.name == "nt":
            output = subprocess.check_output(f"netstat -ano | findstr :{port}", shell=True, text=True)
            pids = set()
            for line in output.strip().splitlines():
                parts = line.split()
                if len(parts) >= 5 and f":{port}" in parts[1]:
                    pids.add(parts[-1])
            for pid in pids:
                if pid != "0":
                    subprocess.run(["taskkill", "/F", "/PID", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            output = subprocess.check_output(["lsof", "-t", f"-i:{port}"], text=True)
            for pid in output.strip().splitlines():
                if pid.isdigit():
                    os.kill(int(pid), 9)
        time.sleep(0.8)
    except Exception as e:
        print(f"Could not terminate existing process: {e}")


def find_free_port(start_port):
    port = start_port + 1
    while is_port_in_use(port):
        port += 1
    return port


def resolve_port(preferred_port):
    if not is_port_in_use(preferred_port):
        return preferred_port
    print(f"\n[!] Port {preferred_port} is currently in use.")
    while True:
        choice = input("Do you want to [k]ill the blocking process or use a [n]ew free port? (k/n): ").strip().lower()
        if choice in ("k", "kill"):
            kill_process_on_port(preferred_port)
            if not is_port_in_use(preferred_port):
                return preferred_port
            return find_free_port(preferred_port)
        elif choice in ("n", "new"):
            return find_free_port(preferred_port)


def get_available_languages():
    langs = []
    if LANG_DIR.exists():
        for f in sorted(LANG_DIR.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                langs.append({
                    "code": data.get("language_code", f.stem),
                    "name": data.get("name", f.stem.upper()),
                    "file": f.name
                })
            except Exception:
                pass
    if not langs:
        langs.append({"code": "de", "name": "Deutsch", "file": "de.json"})
    return langs


def load_language_config(lang_code):
    lang_file = LANG_DIR / f"{lang_code}.json"
    if not lang_file.exists():
        lang_file = LANG_DIR / "de.json"
    if lang_file.exists():
        return json.loads(lang_file.read_text(encoding="utf-8"))
    return DEFAULT_DE_LANG


def find_refs(words, lang_config, custom_tags=None):
    single = lang_config.get("single_books", {})
    toks = [(m.group().lower(), t, wi) for wi, (t, w) in enumerate(words) for m in re.finditer(r"\d+|[^\W\d_]+|[,:–-]", w)]
    found = []
    i = 0
    while i < len(toks):
        w, t, wi = toks[i]
        book, j = None, i + 1
        if w in single:
            book = single[w]
            ref_parts = [book]
            if j < len(toks) and toks[j][0].isdigit():
                ref_parts.append(toks[j][0])
                j += 1
                if j < len(toks) and toks[j][0] in (",", ":"):
                    j += 1
                    if j < len(toks) and toks[j][0].isdigit():
                        ref_parts[-1] = f"{ref_parts[-1]}, {toks[j][0]}"
                        j += 1
            book = " ".join(ref_parts)
        if book:
            text = " ".join(x for _, x in words[max(wi, 0):wi + 28])
            if not (found and found[-1]["ref"] == book and t - found[-1]["t"] < 90):
                found.append({"t": round(max(t - 1, 0), 1), "ref": book, "text": text})
            i = max(j, i + 1)
        else:
            i += 1
    if custom_tags:
        tags = [tag.strip().lower() for tag in custom_tags.split(",") if tag.strip()]
        for wi, (t, w) in enumerate(words):
            w_lower = w.lower().strip(".,!?:;„“")
            if w_lower in tags:
                ref_label = f"Tag: {w.capitalize()}"
                text = " ".join(x for _, x in words[max(wi - 3, 0):wi + 16])
                if not any(f["ref"] == ref_label and abs(f["t"] - t) < 15 for f in found):
                    found.append({"t": round(max(t - 0.5, 0), 1), "ref": ref_label, "text": text})
    found.sort(key=lambda x: x["t"])
    return found


def detect_slide_in_video(video_path, timestamp_sec):
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return False
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(timestamp_sec)) * 1000.0)
        ret, frame = cap.read()
        cap.release()
        if not ret or frame is None:
            return False
        h, w, _ = frame.shape
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 60, 160)
        edge_density = float((edges > 0).mean())
        bright_ratio = float((gray > 200).mean())
        return (bright_ratio > 0.22 and edge_density > 0.04) or (edge_density > 0.09 and w > 0 and h > 0)
    except Exception:
        return False


def compute_slide_features_extended(video_path, timestamp_sec):
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return None
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(timestamp_sec)) * 1000.0)
        ret, frame = cap.read()
        cap.release()
        if not ret or frame is None:
            return None

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, _ = gray.shape
        edges = cv2.Canny(gray, 60, 160)
        lower_band = gray[int(h * 0.72):, :]
        lower_edges = edges[int(h * 0.72):, :]

        resized = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
        diff = resized[:, 1:] > resized[:, :-1]
        dhash = "".join("1" if v else "0" for v in diff.flatten())

        return {
            "bright_ratio": round(float((gray > 200).mean()), 4),
            "edge_density": round(float((edges > 0).mean()), 4),
            "mean_luma": round(float(gray.mean() / 255.0), 4),
            "laplacian_var": round(float(min(cv2.Laplacian(gray, cv2.CV_64F).var() / 500.0, 1.0)), 4),
            "lower_band_edge_density": round(float((lower_edges > 0).mean()), 4),
            "lower_band_luma": round(float(lower_band.mean() / 255.0), 4),
            "dhash": dhash,
        }
    except Exception:
        return None


def hamming_similarity(h1, h2):
    if not h1 or not h2 or len(h1) != len(h2):
        return 0.0
    same = sum(1 for a, b in zip(h1, h2) if a == b)
    return same / len(h1)


def diagnose_missed_slide(feats):
    if not feats:
        return ["frame_unreadable"]
    reasons = []
    if feats["mean_luma"] < 0.22 and feats["edge_density"] >= 0.025:
        reasons.append("dark_slide_or_dark_mode")
    if feats["edge_density"] < 0.04:
        reasons.append("low_edge_density_photo_or_soft_slide")
    if feats["bright_ratio"] <= 0.22:
        reasons.append("below_bright_ratio_threshold")
    if feats["lower_band_edge_density"] > feats["edge_density"] * 1.6:
        reasons.append("possible_lower_third_or_caption_layout")
    if not reasons:
        reasons.append("threshold_mismatch_or_new_layout")
    return reasons


def refit_slide_weights(min_samples=12, lr=0.25, epochs=300):
    if not SLIDE_FEEDBACK_FILE.exists():
        return
    rows = []
    for line in SLIDE_FEEDBACK_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            f = obj["features"]
            x = [f["bright_ratio"], f["edge_density"], f["mean_luma"], f["laplacian_var"]]
            rows.append((x, float(obj["label"])))
        except Exception:
            continue
    if len(rows) < min_samples:
        return

    w = [1.5, 4.0, 0.5, 0.2]
    b = -1.2
    for _ in range(epochs):
        for x, y in rows:
            z = b + sum(wi * xi for wi, xi in zip(w, x))
            pred = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))
            err = pred - y
            for i in range(len(w)):
                w[i] -= lr * err * x[i]
            b -= lr * err

    SLIDE_MODEL_FILE.write_text(
        json.dumps({"weights": w, "bias": b, "samples": len(rows)}, indent=2),
        encoding="utf-8",
    )


def record_slide_feedback(video_path, timestamp_sec, label, reason=""):
    feats = compute_slide_features_extended(video_path, timestamp_sec) if video_path else None
    if not feats:
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "t": float(timestamp_sec),
        "label": int(bool(label)),
        "reason": reason,
        "features": {k: v for k, v in feats.items() if k != "dhash"},
    }
    with open(SLIDE_FEEDBACK_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    refit_slide_weights()


def update_slide_fingerprints_and_report(video_path, timestamp_sec, label, slide_image_path=None):
    feats = compute_slide_features_extended(video_path, timestamp_sec)
    if not feats:
        return None

    reasons = diagnose_missed_slide(feats) if int(bool(label)) == 1 else []
    record_slide_feedback(video_path, timestamp_sec, label, reason=",".join(reasons) or "manual_check")

    fps = load_json_safe(SLIDE_FINGERPRINTS_FILE, [])
    best_sim = 0.0
    if int(bool(label)) == 1:
        best_sim = max([hamming_similarity(feats["dhash"], item.get("dhash", "")) for item in fps] + [0.0])
        fps.append({
            "t": float(timestamp_sec),
            "dhash": feats["dhash"],
            "source_image": Path(slide_image_path).name if slide_image_path else "",
            "reasons": reasons,
        })
        fps = fps[-200:]
        SLIDE_FINGERPRINTS_FILE.write_text(json.dumps(fps, ensure_ascii=False, indent=2), encoding="utf-8")

    report = load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}})
    event = {
        "t": float(timestamp_sec),
        "label": int(bool(label)),
        "reasons": reasons,
        "best_fingerprint_similarity": round(best_sim, 3),
        "features": {k: v for k, v in feats.items() if k != "dhash"},
    }
    report["events"] = (report.get("events") or [])[-100:] + [event]
    counts = report.get("reason_counts") or {}
    for r in reasons:
        counts[r] = int(counts.get(r, 0)) + 1
    report["reason_counts"] = counts
    SLIDE_DIAG_REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return event


def detect_slide_in_video_calibrated(video_path, timestamp_sec):
    if detect_slide_in_video(video_path, timestamp_sec):
        return True
    feats = compute_slide_features_extended(video_path, timestamp_sec)
    if not feats:
        return False

    fps = load_json_safe(SLIDE_FINGERPRINTS_FILE, [])
    if fps and any(hamming_similarity(feats.get("dhash", ""), item.get("dhash", "")) >= 0.90 for item in fps):
        return True

    model_data = load_json_safe(SLIDE_MODEL_FILE, {})
    weights = model_data.get("weights")
    bias = model_data.get("bias")
    if not weights or bias is None:
        return False
    x = [feats["bright_ratio"], feats["edge_density"], feats["mean_luma"], feats["laplacian_var"]]
    z = float(bias) + sum(float(w) * float(xi) for w, xi in zip(weights, x))
    prob = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))
    return prob >= 0.65


def find_overlapping_shorts(plan, start_sec, end_sec):
    affected = []
    for cand in (plan.get("short_candidates") or []):
        c_start = float(cand.get("start_sec", 0.0))
        c_end = float(cand.get("end_sec", c_start))
        overlap = max(0.0, min(end_sec, c_end) - max(start_sec, c_start))
        if overlap > 0.0:
            affected.append({"candidate": cand, "overlap_sec": round(overlap, 1)})
    return affected


def extract_best_thumbnail(video_path, output_image_path, job=None):
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return False
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if total_frames <= 0 or width <= 0:
            cap.release()
            return False
        face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        smile_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_smile.xml")
        start_f = int(total_frames * 0.08)
        end_f = int(total_frames * 0.92)
        if end_f <= start_f:
            start_f, end_f = 0, total_frames
        num_samples = 45
        step = max(1, (end_f - start_f) // num_samples)
        best_score = -1.0
        best_frame = None
        fallback_frame = None
        for idx, frame_no in enumerate(range(start_f, end_f, step)):
            if job and job.get("state") == "cancelled":
                cap.release()
                return False
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            if fallback_frame is None and idx == num_samples // 2:
                fallback_frame = frame.copy()
            scale = 640.0 / width
            small = cv2.resize(frame, (640, int(height * scale)))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharpness = cv2.Laplacian(gray, cv2.CV_64F).var()
            if sharpness < 35:
                continue
            faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(40, 40))
            if len(faces) == 0:
                continue
            fx, fy, fw, fh = max(faces, key=lambda r: r[2] * r[3])
            face_area_ratio = (fw * fh) / (640.0 * (height * scale))
            face_cx = (fx + fw / 2.0) / 640.0
            center_score = 1.0 - abs(0.5 - face_cx)
            roi_gray = gray[fy + fh // 2:fy + fh, fx:fx + fw]
            smiles = smile_cascade.detectMultiScale(roi_gray, scaleFactor=1.5, minNeighbors=12)
            expression_bonus = 1.35 if len(smiles) > 0 else 1.0
            brightness = gray.mean()
            if brightness < 45 or brightness > 225:
                continue
            score = sharpness * (face_area_ratio * 100) * center_score * expression_bonus
            if score > best_score:
                best_score = score
                best_frame = frame.copy()
        cap.release()
        chosen = best_frame if best_frame is not None else fallback_frame
        if chosen is not None:
            cv2.imwrite(str(output_image_path), chosen, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            return True
        return False
    except Exception as e:
        print(f"[WARN] Thumbnail extraction failed: {e}")
        return False


def extract_template_text(template_path):
    ext = template_path.suffix.lower()
    if ext == ".docx":
        from docx import Document
        doc = Document(str(template_path))
        lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_txt = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
                if row_txt:
                    lines.append(row_txt)
        return "\n".join(lines[:10])
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(template_path))
            chunks = []
            for page in reader.pages[:2]:
                txt = (page.extract_text() or "").strip()
                if txt:
                    chunks.append(txt)
            return " ".join(" ".join(chunks).split())[:260]
        except Exception:
            return ""
    raise ValueError("Aktuell werden für Thumbnail-Vorlagen nur .pdf und .docx unterstützt.")


def wrap_text_lines(draw, text, font, max_width, max_lines=5):
    words = (text or "").split()
    if not words:
        return []
    lines = []
    current = words[0]
    for w in words[1:]:
        test = f"{current} {w}"
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = test
        else:
            lines.append(current)
            current = w
    lines.append(current)
    return lines[:max_lines]


def hex_to_rgb(hex_str, fallback=(30, 41, 59)):
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
        except Exception:
            pass
    return fallback


def generate_custom_thumbnail_job(p):
    job = JOBS[p["jid"]]
    ui_lang = p.get("ui_lang", "de")
    sid = p["sid"]
    d = WORK / sid
    OUT.mkdir(exist_ok=True)
    brand = get_brand()
    try:
        job["msg"] = get_msg(ui_lang, "thumb_building")
        job["pct"] = 15
        best_scene = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        if not best_scene.exists():
            v_files = list(d.glob("video.*"))
            if v_files:
                job["msg"] = get_msg(ui_lang, "extracting_thumb")
                job["pct"] = 30
                extract_best_thumbnail(v_files[0], best_scene, job=job)
        if job.get("state") == "cancelled":
            return
        from PIL import Image, ImageDraw, ImageFont, ImageOps
        bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
        primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
        secondary_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
        fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
        canvas_w, canvas_h = 1280, 720
        canvas = Image.new("RGB", (canvas_w, canvas_h), bg_rgb)
        draw = ImageDraw.Draw(canvas)
        speaker_box = (48, 64, 620, 656)
        draw.rounded_rectangle(speaker_box, radius=24, fill=(30, 41, 59), outline=primary_rgb, width=3)
        if best_scene.exists():
            sp_img = Image.open(str(best_scene)).convert("RGB")
            sp_fitted = ImageOps.fit(sp_img, (speaker_box[2] - speaker_box[0] - 12, speaker_box[3] - speaker_box[1] - 12), method=Image.Resampling.LANCZOS)
            canvas.paste(sp_fitted, (speaker_box[0] + 6, speaker_box[1] + 6))
        job["pct"] = 60
        template_note = ""
        tpl_name = p.get("template_file")
        if tpl_name:
            tpl_path = d / Path(tpl_name).name
            if tpl_path.exists():
                template_note = extract_template_text(tpl_path)
        panel_box = (652, 64, 1232, 656)
        draw.rounded_rectangle(panel_box, radius=24, fill=(23, 32, 50), outline=secondary_rgb, width=2)
        try:
            title_font = ImageFont.truetype("arialbd.ttf", 48)
            body_font = ImageFont.truetype("arial.ttf", 24)
            badge_font = ImageFont.truetype("arialbd.ttf", 18)
        except Exception:
            title_font = ImageFont.load_default()
            body_font = ImageFont.load_default()
            badge_font = ImageFont.load_default()
        thumb_title = (p.get("thumb_title") or "Predigt").strip()
        church_badge = (brand.get("church_name") or "PREACHCUT").upper()[:24]
        draw.rounded_rectangle((684, 96, 920, 132), radius=8, fill=primary_rgb)
        draw.text((700, 103), church_badge, fill=fg_rgb, font=badge_font)
        y_cursor = 160
        for line in wrap_text_lines(draw, thumb_title, title_font, 516):
            draw.text((684, y_cursor), line, fill=fg_rgb, font=title_font)
            y_cursor += 60
        if template_note:
            y_cursor += 18
            draw.line((684, y_cursor, 1200, y_cursor), fill=(71, 85, 105), width=2)
            y_cursor += 20
            for line in wrap_text_lines(draw, template_note, body_font, 516):
                draw.text((684, y_cursor), line, fill=(203, 213, 225), font=body_font)
                y_cursor += 34
        job["pct"] = 85
        out_custom = OUT / "Sermon_Thumbnail_Custom.jpg"
        canvas.save(str(out_custom), format="JPEG", quality=95)
        if not best_scene.exists():
            shutil.copy(str(out_custom), str(best_scene))
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "thumb_done"), thumbnail=out_custom.name, template_excerpt=template_note)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def render_brand_short_overlay_image(part_label, verse_text, out_path):
    from PIL import Image, ImageDraw, ImageFont
    brand = get_brand()
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    img = Image.new("RGB", (1080, 1920), bg_rgb)
    draw = ImageDraw.Draw(img)
    try:
        ref_font = ImageFont.truetype("arialbd.ttf", 46)
        verse_font = ImageFont.truetype("arial.ttf", 52)
        sub_font = ImageFont.truetype("arialbd.ttf", 28)
    except Exception:
        ref_font = ImageFont.load_default()
        verse_font = ImageFont.load_default()
        sub_font = ImageFont.load_default()
    draw.rounded_rectangle((80, 260, 1000, 1660), radius=36, fill=(24, 34, 54), outline=primary_rgb, width=4)
    draw.text((130, 320), (part_label or "").strip(), fill=accent_rgb, font=ref_font)
    draw.line((130, 395, 950, 395), fill=primary_rgb, width=3)
    y = 450
    for line in wrap_text_lines(draw, verse_text or "", verse_font, 820, max_lines=10):
        draw.text((130, y), line, fill=fg_rgb, font=verse_font)
        y += 72
    church = (brand.get("church_name") or "").strip()
    if church:
        draw.text((130, 1560), church, fill=accent_rgb, font=sub_font)
    img.save(str(out_path), format="JPEG", quality=92)


def try_local_llm_youtube_copy(base_topic, prompt, ui_lang):
    models_dir = BASE / "models"
    if not models_dir.exists():
        return None
    gguf_files = list(models_dir.glob("*.gguf"))
    if not gguf_files:
        return None
    try:
        from gpt4all import GPT4All
        llm = GPT4All(gguf_files[0].name, model_path=str(models_dir), allow_download=False)
        ask = (
            f"Create 3 concise YouTube video titles (one per line, max 80 chars) and a short 2-sentence description "
            f"in {'German' if ui_lang == 'de' else 'English'} for a sermon titled '{base_topic}'. Context: {prompt}"
        )
        out = llm.generate(ask, max_tokens=220).strip()
        lines = [ln.strip(" -•123.") for ln in out.splitlines() if ln.strip()]
        if len(lines) >= 2:
            return lines[:3], "\n".join(lines[3:]) if len(lines) > 3 else lines[-1]
    except Exception:
        pass
    return None


def derive_topic_from_segments(segments, fallback_prompt="", church_name="Predigt"):
    prompt_clean = (fallback_prompt or "").strip()
    if prompt_clean:
        return prompt_clean[:90]
    refs = []
    snippets = []
    for seg in (segments or [])[:6]:
        ref = (seg.get("ref") or "").strip()
        if ref and not ref.startswith("Tag:") and ref not in refs:
            refs.append(ref)
        txt = " ".join((seg.get("text") or "").split())
        if txt:
            snippets.append(txt)
    if refs:
        return f"{', '.join(refs[:2])} – Predigt"
    if snippets:
        words = snippets[0].split()[:7]
        return " ".join(words)
    return church_name


def build_youtube_assist(p):
    title_seed = (p.get("title") or "").strip()
    prompt = (p.get("prompt") or "").strip()
    custom_note = (p.get("custom_addition") or "").strip()
    ui_lang = p.get("ui_lang", "de")
    brand = get_brand()
    base_topic = title_seed or (prompt[:60] if prompt else ("Predigt & Impulse" if ui_lang == "de" else "Sermon & Takeaways"))
    llm_res = try_local_llm_youtube_copy(base_topic, prompt, ui_lang)
    if llm_res:
        suggestions, llm_desc = llm_res
        desc_parts = [llm_desc]
        if custom_note:
            desc_parts.append(custom_note)
        links = [x for x in (brand.get("website_url"), brand.get("instagram_url")) if x]
        if links:
            desc_parts.append("\n".join(links))
        return {"ok": True, "title_suggestions": suggestions, "description": "\n\n".join(desc_parts)}
    if ui_lang == "en":
        suggestions = [
            f"{base_topic} | Sermon & Key Takeaways",
            f"Why {base_topic} Matters Today",
            f"{base_topic} – Practical Faith for Everyday Life"
        ][:3]
        desc_parts = [prompt] if prompt else [f"Full sermon message on {base_topic}."]
    else:
        suggestions = [
            f"{base_topic} | Predigt & Merksätze",
            f"Warum {base_topic} heute zählt",
            f"{base_topic} – Klarer Glaube im Alltag"
        ][:3]
        desc_parts = [prompt] if prompt else [f"Predigt zum Thema {base_topic}."]
    if custom_note:
        desc_parts.append(custom_note)
    links = [x for x in (brand.get("website_url"), brand.get("instagram_url")) if x]
    if links:
        desc_parts.append("\n".join(links))
    return {"ok": True, "title_suggestions": suggestions, "description": "\n\n".join(desc_parts)}


def probe(f):
    t = subprocess.run([FF, "-i", str(f)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    return (int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 5)


def run_ffmpeg_with_logging(cmd, job, desc, start_pct, end_pct, total_duration=None):
    if job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    job["msg"] = desc
    job["pct"] = start_pct
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in process.stdout:
        if job.get("state") == "cancelled":
            process.terminate()
            raise InterruptedError("Cancelled")
        stripped = line.strip()
        if stripped:
            m = re.search(r"time=(\d+):(\d+):([\d.]+)", stripped)
            if m and total_duration and total_duration > 0:
                cur_sec = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
                ratio = min(1.0, cur_sec / total_duration)
                job["pct"] = start_pct + int((end_pct - start_pct) * ratio)
    ret = process.wait()
    if job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    if ret != 0:
        raise RuntimeError(f"{desc} failed with exit code {ret}")
    job["pct"] = end_pct


def analyze(p):
    job, d = JOBS[p["jid"]], WORK / p["sid"]
    sid = p["sid"]
    lang_code = p.get("language", "de")
    ui_lang = p.get("ui_lang", "de")
    custom_tags = p.get("custom_tags", "")
    lang_config = load_language_config(lang_code)
    whisper_lang = lang_config.get("whisper_language", lang_code)
    hint = lang_config.get("hint", "")
    brand = get_brand()
    max_chars = int(brand.get("short_overlay", {}).get("max_chars_per_part", 115))
    try:
        words_file = d / "words.json"
        if words_file.exists() and not p.get("force_retranscribe", False):
            job["msg"] = get_msg(ui_lang, "loading_prev")
            job["pct"] = 50
            all_word_objs = json.loads(words_file.read_text(encoding="utf-8"))
            words = [(w["start"], w["word"]) for w in all_word_objs]
        else:
            check_whisper_av_compatibility()
            from faster_whisper import WhisperModel
            job["msg"] = get_msg(ui_lang, "loading_model", lang=lang_code.upper())
            try:
                model = WhisperModel("base", device="cuda", compute_type="float16")
            except Exception:
                try:
                    model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
                except Exception:
                    model = WhisperModel("base", device="cpu", compute_type="int8")
            if job.get("state") == "cancelled":
                return
            user_prompt = p.get("prompt", "").strip()
            full_prompt = f"{user_prompt}. {hint}" if user_prompt else hint
            video_path = next(d.glob("video.*"))
            segs, info = model.transcribe(str(video_path), language=whisper_lang, vad_filter=True, word_timestamps=True, initial_prompt=full_prompt)
            words = []
            all_word_objs = []
            for sg in segs:
                if job.get("state") == "cancelled":
                    return
                for w in (sg.words or []):
                    w_text = w.word.strip()
                    words.append((w.start, w_text))
                    all_word_objs.append({"start": w.start, "end": w.end, "word": w_text})
                job["pct"] = min(99, round(100 * sg.end / max(info.duration, 1)))
                job["msg"] = get_msg(ui_lang, "detecting", min=int(sg.end // 60), total=int(info.duration // 60))
            if job.get("state") == "cancelled":
                return
            words_file.write_text(json.dumps(all_word_objs, ensure_ascii=False), encoding="utf-8")

        raw_refs = find_refs(words, lang_config, custom_tags)
        video_path = next(d.glob("video.*"), None)
        plan = load_session_plan(sid)
        segments = []
        candidates = []
        for idx, r in enumerate(raw_refs):
            t_val = float(r.get("t", 0.0))
            has_slide = detect_slide_in_video_calibrated(video_path, t_val) if video_path else False
            parts = split_scripture_for_short(r.get("ref"), r.get("text"), t_val, t_val + 25.0, max_chars=max_chars, word_objs=all_word_objs)
            segments.append({
                "id": f"seg_{idx+1}",
                "ref": r.get("ref"),
                "t": t_val,
                "text": r.get("text"),
                "slide_present_in_video": has_slide,
                "parts": parts
            })
            for p_idx, part in enumerate(parts):
                candidates.append({
                    "id": f"cand_{idx+1}_{p_idx+1}",
                    "label": part["part_label"],
                    "text": part["text"],
                    "start_sec": part["start_sec"],
                    "end_sec": part["end_sec"],
                    "use_brand_overlay": has_slide,
                    "selected": p_idx == 0 and idx == 0
                })
        plan["segments"] = segments
        plan["short_candidates"] = candidates
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), refs=raw_refs, session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92):
    clip_start = float(chosen_cand["start_sec"]) if chosen_cand else min(60.0, max(0.0, total_dur * 0.2))
    if clip_start + 60.0 > total_dur:
        clip_start = max(0.0, total_dur - 60.0)
    clip_dur = min(60.0, max(5.0, total_dur - clip_start))
    if chosen_cand and chosen_cand.get("use_brand_overlay"):
        overlay_img = d / Path(chosen_cand["patched_slide_file"]).name if chosen_cand.get("patched_slide_file") else (d / "short_brand_layer.jpg")
        if not overlay_img.exists():
            overlay_img = d / "short_brand_layer.jpg"
            render_brand_short_overlay_image(chosen_cand.get("label", ""), chosen_cand.get("text", ""), overlay_img)
        cmd_short = [
            FF, "-y", "-loop", "1", "-framerate", "25", "-t", f"{clip_dur}", "-i", str(overlay_img),
            "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src),
            "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac",
            str(out_short)
        ]
    else:
        cmd_short = [
            FF, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src),
            "-vf", "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920,setsar=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac",
            str(out_short)
        ]
    run_ffmpeg_with_logging(cmd_short, job, get_msg(ui_lang, "rendering_short"), start_pct, end_pct, total_duration=clip_dur)


def render_short_only_job(p):
    sid, job, d = p["sid"], JOBS[p["jid"]], WORK / p["sid"]
    ui_lang = p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        if p.get("short_candidates") is not None:
            plan["short_candidates"] = p["short_candidates"]
            save_session_plan(sid, plan)
        candidates = plan.get("short_candidates") or []
        chosen_cand = p.get("candidate") or next((c for c in candidates if c.get("selected")), candidates[0] if candidates else None)
        out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
        render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=15, end_pct=98)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[out_short.name], session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def apply_long_slide_overlay_job(p):
    sid, job, d = p["sid"], JOBS[p["jid"]], WORK / p["sid"]
    ui_lang = p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    try:
        src_long = OUT / "Sermon_Longversion_16x9.mp4"
        if not src_long.exists():
            raise FileNotFoundError("Sermon_Longversion_16x9.mp4 fehlt noch.")

        start_sec = max(0.0, float(p.get("start_sec", 0.0)))
        end_sec = float(p.get("end_sec", start_sec + 15.0))
        if end_sec <= start_sec:
            end_sec = start_sec + 15.0

        slide_img = d / Path(p.get("slide_file", "")).name if p.get("slide_file") else None
        if not slide_img or not slide_img.exists():
            slide_img = d / "long_slide_overlay.jpg"
            render_brand_short_overlay_image(p.get("ref") or "Folie", p.get("text") or "", slide_img)

        tmp_out = OUT / "Sermon_Longversion_16x9_patched.mp4"
        vf = (
            f"[1:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
            f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=rgba[ov];"
            f"[0:v][ov]overlay=0:0:enable='between(t,{start_sec},{end_sec})'[vout]"
        )
        cmd = [
            FF, "-y", "-i", str(src_long), "-loop", "1", "-i", str(slide_img),
            "-filter_complex", vf, "-map", "[vout]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-c:a", "copy", "-movflags", "+faststart",
            str(tmp_out)
        ]
        run_ffmpeg_with_logging(cmd, job, "Blende fehlende Folie in 16:9 ein...", 15, 70, total_duration=max(1.0, end_sec - start_sec))
        shutil.move(str(tmp_out), str(src_long))

        src_video = next(d.glob("video.*"), None)
        diag_event = update_slide_fingerprints_and_report(src_video, start_sec, 1, slide_image_path=slide_img)

        overlapping = find_overlapping_shorts(plan, start_sec, end_sec)
        affected_ids = {item["candidate"]["id"] for item in overlapping}
        short_rerendered = False

        if affected_ids:
            for cand in (plan.get("short_candidates") or []):
                if cand.get("id") in affected_ids:
                    cand["use_brand_overlay"] = True
                    cand["patched_slide_file"] = slide_img.name

            if not pause_for_checkpoints or p.get("auto_rerender_short", False):
                chosen = next((c for c in (plan.get("short_candidates") or []) if c.get("id") in affected_ids and c.get("selected")), None)
                if not chosen and overlapping:
                    chosen = overlapping[0]["candidate"]
                if chosen and src_video:
                    out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
                    render_short_clip(src_video, d, out_short, chosen, probe(src_video), job, ui_lang, start_pct=72, end_pct=96)
                    short_rerendered = True

        overlays = plan.setdefault("long_slide_overlays", [])
        overlays.append({
            "start_sec": start_sec,
            "end_sec": end_sec,
            "ref": p.get("ref", ""),
            "file": slide_img.name,
            "affected_short_ids": sorted(affected_ids),
            "short_rerendered": short_rerendered,
            "diagnostics": diag_event,
        })
        save_session_plan(sid, plan)

        job.update(
            state="done",
            pct=100,
            msg=get_msg(ui_lang, "done"),
            files=[src_long.name],
            session_plan=plan,
            overlapping_shorts=overlapping,
            short_rerendered=short_rerendered,
            diagnostics=diag_event,
        )
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def process(p):
    sid, job, d = p["sid"], JOBS[p["jid"]], WORK / p["sid"]
    ui_lang = p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        trim_start = max(0.0, float(p.get("trim_start", plan.get("trim", {}).get("start_sec", 0.0)) or 0.0))
        trim_end_raw = p.get("trim_end", plan.get("trim", {}).get("end_sec"))
        trim_end = min(total_dur, float(trim_end_raw)) if trim_end_raw is not None else total_dur
        if trim_end <= trim_start:
            trim_end = total_dur
        active_dur = max(1.0, trim_end - trim_start)
        plan["trim"] = {"start_sec": trim_start, "end_sec": trim_end, "source": p.get("source", "manual")}
        save_session_plan(sid, plan)

        out_main = OUT / "Sermon_Longversion_16x9.mp4"
        out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
        out_thumb = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        intro_file = list(d.glob("intro.*"))
        outro_file = list(d.glob("outro.*"))
        has_intro, has_outro = len(intro_file) > 0, len(outro_file) > 0
        job["msg"] = get_msg(ui_lang, "starting_render")
        job["pct"] = 5
        fit_full = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
        enc_fast = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
        trimmed_sermon = d / "trimmed_sermon.mp4"
        cmd_trim = [FF, "-y", "-ss", f"{trim_start}", "-t", f"{active_dur}", "-i", str(src), "-vf", fit_full, "-r", "25"] + enc_fast + [str(trimmed_sermon)]
        run_ffmpeg_with_logging(cmd_trim, job, get_msg(ui_lang, "rendering_split"), 10, 52, total_duration=active_dur)
        if has_intro or has_outro:
            concat_list = d / "concat.txt"
            with open(concat_list, "w") as cl:
                if has_intro:
                    intro_conv = d / "intro_conv.mp4"
                    intro_dur = probe(intro_file[0])
                    run_ffmpeg_with_logging([FF, "-y", "-i", str(intro_file[0]), "-vf", fit_full, "-r", "25"] + enc_fast + [str(intro_conv)], job, get_msg(ui_lang, "conv_intro"), 52, 58, total_duration=intro_dur)
                    cl.write("file 'intro_conv.mp4'\n")
                cl.write(f"file '{trimmed_sermon.name}'\n")
                if has_outro:
                    outro_conv = d / "outro_conv.mp4"
                    outro_dur = probe(outro_file[0])
                    run_ffmpeg_with_logging([FF, "-y", "-i", str(outro_file[0]), "-vf", fit_full, "-r", "25"] + enc_fast + [str(outro_conv)], job, get_msg(ui_lang, "conv_outro"), 58, 66, total_duration=outro_dur)
                    cl.write("file 'outro_conv.mp4'\n")
            run_ffmpeg_with_logging([FF, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(out_main)], job, get_msg(ui_lang, "concat"), 66, 74, total_duration=active_dur)
        else:
            shutil.copy(str(trimmed_sermon), str(out_main))

        job["pct"] = 75
        candidates = plan.get("short_candidates") or []
        chosen_cand = next((c for c in candidates if c.get("selected")), candidates[0] if candidates else None)
        render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92)
        job["msg"] = get_msg(ui_lang, "extracting_thumb")
        job["pct"] = 94
        has_thumb = extract_best_thumbnail(src, out_thumb, job=job)
        out_files = [out_main.name, out_short.name]
        if has_thumb:
            out_files.append(out_thumb.name)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=out_files, thumbnail=out_thumb.name if has_thumb else None)
    except InterruptedError:
        print(f"[INFO] Render job {p['jid']} aborted by user.")
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def run_agent_workflow_job(p):
    sid, job, d = p["sid"], JOBS[p["jid"]], WORK / p["sid"]
    ui_lang = p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    words_file = d / "words.json"

    try:
        job["msg"] = get_msg(ui_lang, "agent_running")
        job["pct"] = 5
        src = next(d.glob("video.*"), None)

        if src and (not words_file.exists() or not plan.get("segments") or p.get("force_retranscribe")):
            analyze_jid = p["jid"] + "_a"
            JOBS[analyze_jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "loading_model", lang=p.get("language", "de").upper()), "files": [], "refs": []}
            analyze({
                "sid": sid,
                "jid": analyze_jid,
                "ui_lang": ui_lang,
                "language": p.get("language", "de"),
                "prompt": p.get("prompt") or "",
                "custom_tags": p.get("custom_tags") or "Merksatz, Punkt, Gedanke",
                "force_retranscribe": bool(p.get("force_retranscribe", False))
            })
            plan = load_session_plan(sid)

        if job.get("state") == "cancelled":
            return

        slide_hits = [s for s in (plan.get("segments") or []) if s.get("slide_present_in_video")]
        slides_detected = len(slide_hits) > 0
        if src and not slides_detected:
            dur = probe(src)
            sample_times = [dur * 0.15, dur * 0.35, dur * 0.55, dur * 0.75] if dur > 20 else [dur * 0.5]
            slides_detected = any(detect_slide_in_video_calibrated(src, t) for t in sample_times)

        needs_slide_intervention = bool(src) and not slides_detected
        slide_notice = (
            "Keine Folien im Video erkannt – Gemeinde-Layer kann beim Short einzeln umgeschaltet werden."
            if needs_slide_intervention else
            "Folien im Video erkannt – Gemeinde-Layer ist optional."
        )

        all_word_objs = load_json_safe(words_file, [])
        if src:
            dur = probe(src)
            lead_trim = 15.0 if dur > 90 else 0.0
            tail_trim = max(lead_trim + 10.0, dur - 10.0) if dur > 90 else dur
            plan["trim"] = {"start_sec": round(lead_trim, 1), "end_sec": round(tail_trim, 1), "source": "agent"}

        brand = get_brand()
        max_chars = int(brand.get("short_overlay", {}).get("max_chars_per_part", 115))
        if plan.get("segments"):
            cands = []
            for idx, seg in enumerate(plan["segments"]):
                parts = seg.get("parts") or split_scripture_for_short(
                    seg.get("ref"), seg.get("text"), seg.get("t", 0), seg.get("t", 0) + 25,
                    max_chars=max_chars, word_objs=all_word_objs
                )
                seg["parts"] = parts
                for p_idx, part in enumerate(parts):
                    cands.append({
                        "id": f"cand_{idx+1}_{p_idx+1}",
                        "label": part["part_label"],
                        "text": part["text"],
                        "start_sec": part["start_sec"],
                        "end_sec": part["end_sec"],
                        "use_brand_overlay": bool(seg.get("slide_present_in_video")) or needs_slide_intervention,
                        "selected": idx == 0 and p_idx == 0
                    })
            plan["short_candidates"] = cands

        topic = derive_topic_from_segments(
            plan.get("segments"),
            fallback_prompt=p.get("prompt") or plan.get("youtube", {}).get("description_prompt") or "",
            church_name=brand.get("church_name") or "Predigt"
        )
        transcript_excerpt = " ".join((s.get("text") or "").strip() for s in (plan.get("segments") or [])[:3])[:260]
        combined_prompt = " | ".join(x for x in [(p.get("prompt") or "").strip(), transcript_excerpt] if x)
        yt_assist = build_youtube_assist({
            "ui_lang": ui_lang,
            "title": topic,
            "prompt": combined_prompt,
            "custom_addition": p.get("custom_addition") or plan.get("youtube", {}).get("custom_addition") or ""
        })
        plan["youtube"]["title_suggestions"] = yt_assist["title_suggestions"]
        if yt_assist["title_suggestions"]:
            plan["youtube"]["title"] = yt_assist["title_suggestions"][0]
        plan["youtube"]["description"] = yt_assist["description"]
        plan["slides_check"] = {
            "slides_detected": slides_detected,
            "needs_slide_intervention": needs_slide_intervention,
            "notice": slide_notice
        }
        save_session_plan(sid, plan)

        job["pct"] = 55
        if src:
            render_jid = p["jid"] + "_r"
            JOBS[render_jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "starting_render"), "files": [], "refs": []}
            process({
                "sid": sid,
                "jid": render_jid,
                "ui_lang": ui_lang,
                "trim_start": plan["trim"]["start_sec"],
                "trim_end": plan["trim"]["end_sec"],
                "source": "agent"
            })

        job["pct"] = 85
        try:
            thumb_jid = p["jid"] + "_t"
            JOBS[thumb_jid] = {"state": "run", "pct": 10, "msg": get_msg(ui_lang, "thumb_building"), "files": [], "refs": []}
            generate_custom_thumbnail_job({
                "sid": sid,
                "jid": thumb_jid,
                "ui_lang": ui_lang,
                "thumb_title": plan["youtube"].get("title") or topic
            })
        except Exception as te:
            print(f"[WARN] Thumbnail step skipped due to error: {te}")

        email_info = send_completion_email(
            subject=f"PreachCut fertig: {plan['youtube'].get('title') or sid}",
            body_text=(
                f"Der Agent hat die Session '{sid}' abgeschlossen.\n\n"
                f"Titelvorschlag: {plan['youtube'].get('title')}\n"
                f"Folien-Check: {slide_notice}\n"
                f"Short-Kandidaten: {len(plan.get('short_candidates') or [])}\n"
                f"Ausgabeordner: {OUT}\n"
            )
        )

        job.update(
            state="done",
            pct=100,
            msg=get_msg(ui_lang, "agent_done"),
            session_plan=plan,
            pause_for_checkpoints=bool(pause_for_checkpoints),
            slides_detected=slides_detected,
            needs_slide_intervention=needs_slide_intervention,
            slide_notice=slide_notice,
            email_notification=email_info
        )
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def get_youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    ensure_dirs()
    creds = None
    if YT_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(YT_TOKEN_FILE), YT_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not YT_CLIENT_SECRET.exists():
                raise FileNotFoundError("setup/client_secret.json fehlt.")
            flow = InstalledAppFlow.from_client_secrets_file(str(YT_CLIENT_SECRET), YT_SCOPES)
            creds = flow.run_local_server(port=0)
        YT_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def upload_to_youtube_job(p):
    job = JOBS[p["jid"]]
    ui_lang = p.get("ui_lang", "de")
    try:
        job["msg"] = get_msg(ui_lang, "yt_connecting")
        job["pct"] = 10
        youtube = get_youtube_service()
        from googleapiclient.http import MediaFileUpload
        video_path = OUT / p.get("file", "Sermon_Longversion_16x9.mp4")
        if not video_path.exists():
            raise FileNotFoundError(f"Video nicht gefunden: {video_path.name}")
        body = {
            "snippet": {
                "title": (p.get("title") or "Predigt")[:100],
                "description": p.get("description", ""),
                "categoryId": p.get("category_id", "22"),
            },
            "status": {
                "privacyStatus": p.get("privacy_status", "unlisted"),
                "selfDeclaredMadeForKids": False,
            },
        }
        job["msg"] = get_msg(ui_lang, "yt_uploading")
        job["pct"] = 25
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=4 * 1024 * 1024)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            if job.get("state") == "cancelled":
                return
            status, response = request.next_chunk()
            if status:
                job["pct"] = 25 + int(status.progress() * 60)
        video_id = response.get("id")
        requested_thumb = p.get("thumbnail_file") or "Sermon_Thumbnail_Custom.jpg"
        thumb_path = OUT / Path(requested_thumb).name
        if not thumb_path.exists():
            thumb_path = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        thumb_set = False
        if p.get("set_thumbnail", True) and thumb_path.exists() and video_id:
            job["msg"] = get_msg(ui_lang, "yt_thumb")
            job["pct"] = 90
            try:
                youtube.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")).execute()
                thumb_set = True
            except Exception as te:
                print(f"[WARN] Thumbnail upload failed: {te}")
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "yt_done"), youtube_url=f"https://youtu.be/{video_id}" if video_id else None, thumbnail_set=thumb_set)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, data, ctype="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            return self.send((BASE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/favicon.png":
            fav = BASE / "favicon.png"
            if fav.exists():
                return self.send(fav.read_bytes(), "image/png")
        if path == "/api/languages":
            return self.send(json.dumps(get_available_languages()).encode())
        if path == "/api/health":
            return self.send(json.dumps(get_missing_files_report(), ensure_ascii=False).encode("utf-8"))
        if path == "/api/settings":
            return self.send(json.dumps({"settings": get_settings(), "brand": get_brand()}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/slide-diagnostics":
            report = load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}})
            weights = load_json_safe(SLIDE_MODEL_FILE, {})
            fps = load_json_safe(SLIDE_FINGERPRINTS_FILE, [])
            payload = {
                "report": report,
                "weights": weights,
                "fingerprints_count": len(fps),
            }
            return self.send(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        if path.startswith("/api/session-plan/"):
            sid_val = path[len("/api/session-plan/"):]
            return self.send(json.dumps(load_session_plan(sid_val), ensure_ascii=False).encode("utf-8"))
        if path.startswith("/status/"):
            return self.send(json.dumps(JOBS.get(path[8:], {"state": "error", "msg": "Unknown"})).encode())
        if path.startswith("/video/"):
            sid_part = path[7:]
            d = WORK / sid_part
            if d.exists():
                v_files = list(d.glob("video.*"))
                if v_files:
                    vf = v_files[0]
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(vf.stat().st_size))
                    self.end_headers()
                    with open(vf, "rb") as fh:
                        shutil.copyfileobj(fh, self.wfile, 1 << 20)
                    return
        f = OUT / Path(path).name
        if (path.startswith("/output/") or path.startswith("/fertig/")) and f.exists():
            is_jpg = f.suffix.lower() in (".jpg", ".jpeg")
            ctype = "image/jpeg" if is_jpg else "video/mp4"
            inline = "inline=1" in (parsed.query or "")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(f.stat().st_size))
            if not inline:
                self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1 << 20)
            return
        self.send_error(404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/drop-file":
            raw_name = self.headers.get("X-Filename", "")
            dest_path, rel_display = resolve_drop_destination(raw_name)
            if not dest_path:
                self.send_response(400)
                payload = json.dumps({"ok": False, "error": f"Nicht unterstützter Dateiname: {raw_name}"}).encode("utf-8")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            n = int(self.headers.get("Content-Length", "0"))
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with open(dest_path, "wb") as f:
                while n > 0:
                    c = self.rfile.read(min(n, 1 << 20))
                    if not c:
                        break
                    f.write(c)
                    n -= len(c)
            return self.send(json.dumps({"ok": True, "saved_as": rel_display}, ensure_ascii=False).encode("utf-8"))

        _, _, sid, name = parsed.path.split("/", 3)
        clean = lambda x: re.sub(r"[^\w.\-]", "_", Path(x).name)
        d = WORK / clean(sid)
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob(clean(name).split(".")[0] + ".*"):
            old.unlink()
        n = int(self.headers["Content-Length"])
        with open(d / clean(name), "wb") as f:
            while n > 0:
                c = self.rfile.read(min(n, 1 << 20))
                if not c:
                    break
                f.write(c)
                n -= len(c)
        self.send(b'{"ok":true}')

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/cancel/"):
            jid = path[8:]
            if jid in JOBS:
                JOBS[jid]["state"] = "cancelled"
                JOBS[jid]["msg"] = "Cancelled"
            return self.send(b'{"ok":true}')
        raw_len = int(self.headers.get("Content-Length", "0"))
        p = json.loads(self.rfile.read(raw_len).decode("utf-8")) if raw_len > 0 else {}
        if path == "/api/generate-missing":
            return self.send(json.dumps({"ok": True, "created": generate_missing_files(p.get("ids"))}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/settings":
            return self.send(json.dumps({"ok": True, "settings": save_settings(p.get("settings") or p)}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/brand":
            return self.send(json.dumps({"ok": True, "brand": save_brand(p.get("brand") or p)}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/brand-suggest":
            return self.send(json.dumps({"ok": True, "suggestion": suggest_brand_from_links(p.get("website_url", ""), p.get("instagram_url", ""))}, ensure_ascii=False).encode("utf-8"))
        if path == "/api/youtube-assist":
            return self.send(json.dumps(build_youtube_assist(p), ensure_ascii=False).encode("utf-8"))
        if path == "/api/split-verse":
            sid_for_split = re.sub(r"[^\w\-]", "_", p.get("sid", ""))
            w_objs = load_json_safe(WORK / sid_for_split / "words.json", []) if sid_for_split else []
            parts = split_scripture_for_short(
                p.get("ref", "Bibelstelle"), p.get("text", ""),
                p.get("start_sec", 0.0), p.get("end_sec", 20.0),
                max_chars=int(p.get("max_chars", 115)), word_objs=w_objs
            )
            return self.send(json.dumps({"ok": True, "parts": parts}, ensure_ascii=False).encode("utf-8"))

        p["sid"] = re.sub(r"[^\w\-]", "_", p.get("sid", "default"))
        ui_lang = p.get("ui_lang", "de")

        if path == "/agent-run":
            jid = p.get("jid") or (p["sid"] + "_agent")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "agent_running"), "files": [], "refs": []}
            threading.Thread(target=run_agent_workflow_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        if path == "/render-short-only":
            jid = p.get("jid") or (p["sid"] + "_short")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 10, "msg": get_msg(ui_lang, "rendering_short"), "files": [], "refs": []}
            threading.Thread(target=render_short_only_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        if path == "/render-long-slide-overlay":
            jid = p.get("jid") or (p["sid"] + "_longslide")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 10, "msg": "Blende Folie ein...", "files": [], "refs": []}
            threading.Thread(target=apply_long_slide_overlay_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        if path == "/thumbnail-generate":
            jid = p.get("jid") or (p["sid"] + "_thumb")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "thumb_building"), "files": [], "refs": []}
            threading.Thread(target=generate_custom_thumbnail_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        if path == "/youtube-upload":
            jid = p.get("jid") or (p["sid"] + "_yt")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "yt_connecting"), "files": [], "refs": []}
            threading.Thread(target=upload_to_youtube_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        auto = path == "/analyze"
        jid = p.get("jid") or (p["sid"] + ("a" if auto else "_render"))
        p["jid"] = jid
        JOBS[jid] = {
            "state": "run",
            "pct": 0,
            "msg": get_msg(ui_lang, "loading_model", lang="...") if auto else get_msg(ui_lang, "starting_render"),
            "files": [],
            "refs": []
        }
        threading.Thread(target=analyze if auto else process, args=(p,), daemon=True).start()
        self.send(b'{"ok":true}')


def main():
    global FF
    ensure_dirs()
    FF = resolve_ffmpeg()
    print(f"Using FFmpeg: {FF}")
    port = resolve_port(DEFAULT_PORT)
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    url = f"http://localhost:{port}"
    print(f"\nPreachCut running: {url}\nKeep this window open. Press Ctrl+C to stop.")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down PreachCut...")
        srv.server_close()


if __name__ == "__main__":
    main()
