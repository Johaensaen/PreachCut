"""Paths, defaults, settings/brand/secrets persistence, languages, and helpers."""

import json
import re
import smtplib
import socket
import sys
import threading
import traceback
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SETUP_DIR = BASE / "setup"
CONFIG_DIR = BASE / "config"
BRAND_DIR = BASE / "brand"
STATIC_DIR = BASE / "static"
MODELS_DIR = BASE / "models"
PACKAGES_DIR = BASE / "pakete"
VENV, WORK, OUT = BASE / ".venv", BASE / "work", BASE / "output"
LANG_DIR = BASE / "languages"
LOG_DIR = BASE / "logs"
ERROR_LOG_FILE = LOG_DIR / "preachcut-errors.log"
DEFAULT_PORT = 8766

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
    "youtube_url": "",
    "logo_file": "",
    "verse_template_file": "",
    "thumbnail_template_file": "",
    "thumbnail_placeholder": None,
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
    "lan_access_enabled": False,
    "auto_scroll_enabled": True,
    "ai_highlights_enabled": True,
    "face_tracking_enabled": True,
    "long_speaker_follow_enabled": True,
    "ai_allow_model_download": True,
    "render_quality": "high",
    "render_encoder": "auto",
    "audio_mastering_enabled": True,
    "smart_trim_enabled": True,
    "short_captions_enabled": True,
    "short_tighten_enabled": True,
    "verse_lower_thirds_enabled": True,
    "short_count": 3,
    "endcard_enabled": True,
    "intro_card_enabled": True,
    "preview_first_enabled": True,
    "speaker_name": "",
    "dictionary_words": "",
    "analysis_tags": ["Merksatz", "Punkt", "Gedanke"],
    "analysis_hints": "",
    "speaker_lower_third_enabled": True,
    "logo_corner_enabled": False,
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
gpt4all>=2.8.2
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


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def ensure_dirs():
    for folder in (SETUP_DIR, CONFIG_DIR, BRAND_DIR, WORK, OUT, LANG_DIR, MODELS_DIR, LOG_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_FILE.exists():
        SETTINGS_FILE.write_text(json.dumps(DEFAULT_SETTINGS, ensure_ascii=False, indent=2), encoding="utf-8")
    if not BRAND_FILE.exists():
        BRAND_FILE.write_text(json.dumps(DEFAULT_BRAND, ensure_ascii=False, indent=2), encoding="utf-8")


_ERROR_LOG_LOCK = threading.Lock()


def log_error(context, exc=None, detail=None):
    """Schreibt einen Fehler ins Terminal UND in logs/preachcut-errors.log.

    Vorher landeten viele Fehler nur (oder gar nicht) im Terminal, sodass nach
    dem Schließen des Fensters nichts mehr zum Debuggen übrig war. Die Logdatei
    bleibt bestehen und kann z. B. zusammen mit dem Fehlerdialog kopiert werden.
    Gibt den relativen Pfad der Logdatei zurück.
    """
    if detail is None and exc is not None:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip()
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header = f"[{timestamp}] [FEHLER] {context}"
    body = f"{header}\n{detail or '(keine weiteren Details)'}\n---\n"
    try:
        print(body, file=sys.stderr, flush=True)
    except Exception:
        pass
    try:
        with _ERROR_LOG_LOCK:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(ERROR_LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(body)
    except Exception:
        pass
    return "logs/preachcut-errors.log"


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
    if "smtp_password" in (incoming or {}):
        secrets = load_json_safe(SECRETS_FILE, {})
        if incoming["smtp_password"]:
            secrets["smtp_password"] = incoming["smtp_password"]
        SECRETS_FILE.write_text(json.dumps(secrets, ensure_ascii=False, indent=2), encoding="utf-8")
    clean_incoming = {k: v for k, v in (incoming or {}).items() if k != "smtp_password"}
    merged = deep_merge(current, clean_incoming)
    SETTINGS_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def get_brand():
    brand = deep_merge(DEFAULT_BRAND, load_json_safe(BRAND_FILE, {}))
    # Hintergrund als dunkle Abstufung der Primärfarbe (z. B. Dunkelgrün)
    # statt fast Schwarz, damit das Branding sichtbar bleibt.
    try:
        import colorsys
        colors = brand.setdefault("colors", {})
        def _rgb(v):
            v = str(v or "").lstrip("#")
            return tuple(int(v[i:i+2], 16) for i in (0, 2, 4)) if len(v) == 6 else None
        bg, primary = _rgb(colors.get("short_bg")), _rgb(colors.get("primary"))
        # Neu ableiten, wenn Hintergrund fast schwarz, farblos/matschig
        # oder farblich weit weg von der Primärfarbe ist.
        needs_bg = not bg or sum(bg) / 3 < 42
        if bg and primary:
            bh, bs, _bv = colorsys.rgb_to_hsv(*(c / 255 for c in bg))
            ph, _ps, _pv = colorsys.rgb_to_hsv(*(c / 255 for c in primary))
            hue_gap = min(abs(bh - ph), 1 - abs(bh - ph))
            needs_bg = needs_bg or bs < 0.45 or hue_gap > 0.06
        if primary and needs_bg:
            h, sat, val = colorsys.rgb_to_hsv(*(c / 255 for c in primary))
            if val < 0.30:
                # Primärfarbe schon sehr dunkel: heller Hintergrund (helle
                # Abstufung derselben Farbe) + dunkle Schrift, damit der
                # Kontrast hoch bleibt statt dunkel auf dunkel. Schrift
                # farblich aufgefrischt, falls Primärfarbe matschig ist.
                r, g, b = colorsys.hsv_to_rgb(h, min(0.18, sat * 0.4), 0.94)
                fr, fg_, fb = colorsys.hsv_to_rgb(h, max(0.55, sat), max(0.32, val))
                colors["short_fg"] = "#{:02X}{:02X}{:02X}".format(
                    int(fr * 255), int(fg_ * 255), int(fb * 255))
            else:
                # Dunkle, satte Abstufung (wie dunkles Petrol/Grün),
                # kein Matsch: Sättigung anheben, Helligkeit senken.
                r, g, b = colorsys.hsv_to_rgb(h, max(0.65, min(0.90, sat * 1.15)), 0.30)
                colors["short_fg"] = "#F8FAFC"
            colors["short_bg"] = "#{:02X}{:02X}{:02X}".format(int(r*255), int(g*255), int(b*255))
    except Exception:
        pass
    return brand


def save_brand(incoming):
    ensure_dirs()
    merged = deep_merge(get_brand(), incoming or {})
    BRAND_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def get_msg(ui_lang, key, **kwargs):
    lang_dict = BACKEND_MSGS.get(ui_lang, BACKEND_MSGS["de"])
    msg_template = lang_dict.get(key, BACKEND_MSGS["de"].get(key, key))
    return msg_template.format(**kwargs)


def get_missing_files_report():
    missing = []
    if not YT_CLIENT_SECRET.exists():
        missing.append({"id": "client_secret", "name": "client_secret.json", "target_display": "setup / client_secret.json"})
    if not REQUIREMENTS_FILE.exists():
        missing.append({"id": "requirements", "name": "requirements.txt", "target_display": "setup / requirements.txt"})
    if not (LANG_DIR / "de.json").exists():
        missing.append({"id": "lang_de", "name": "de.json", "target_display": "languages / de.json"})
    return {"ok": len(missing) == 0, "token_exists": YT_TOKEN_FILE.exists(), "missing": missing}


def generate_missing_files(file_ids=None):
    ensure_dirs()
    created = []
    if not REQUIREMENTS_FILE.exists():
        REQUIREMENTS_FILE.write_text(DEFAULT_REQUIREMENTS, encoding="utf-8")
        created.append("setup/requirements.txt")
    if not (LANG_DIR / "de.json").exists():
        (LANG_DIR / "de.json").write_text(json.dumps(DEFAULT_DE_LANG, ensure_ascii=False, indent=2), encoding="utf-8")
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
    if lower.startswith("logo") and lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        ext = Path(safe_name).suffix.lower()
        target = BRAND_DIR / f"logo{ext}"
        b = get_brand()
        b["logo_file"] = f"brand/logo{ext}"
        save_brand(b)
        return target, f"brand/logo{ext}"
    if lower.startswith("verse_template") and lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        ext = Path(safe_name).suffix.lower()
        target = BRAND_DIR / f"verse_template{ext}"
        b = get_brand()
        b["verse_template_file"] = f"brand/verse_template{ext}"
        save_brand(b)
        return target, f"brand/verse_template{ext}"
    if lower.startswith("reference_") and lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".pdf", ".docx")):
        target = BRAND_DIR / "references" / safe_name
        return target, f"brand/references/{safe_name}"
    if lower.startswith("thumb_template") and lower.endswith((".pdf", ".docx", ".png", ".jpg", ".jpeg")):
        ext = Path(safe_name).suffix.lower()
        target = BRAND_DIR / f"thumb_template{ext}"
        b = get_brand()
        b["thumbnail_template_file"] = f"brand/thumb_template{ext}"
        save_brand(b)
        return target, f"brand/thumb_template{ext}"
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
    password = load_json_safe(SECRETS_FILE, {}).get("smtp_password", "")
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
        return {"sent": False, "reason": str(e)}


def get_session_plan_path(sid):
    clean_sid = re.sub(r"[^\w\-]", "_", sid or "default")
    d = WORK / clean_sid
    d.mkdir(parents=True, exist_ok=True)
    return d / "session_plan.json"


def load_session_plan(sid):
    return load_json_safe(get_session_plan_path(sid), {
        "session_id": sid,
        "trim": {"start_sec": 0.0, "end_sec": None, "source": "manual"},
        "segments": [],
        "short_candidates": [],
        "ai_highlights": [],
        "long_slide_overlays": [],
        "slides_check": {"slides_detected": False, "needs_slide_intervention": False, "notice": ""},
        "youtube": {"title": "", "title_suggestions": [], "description_prompt": "", "custom_addition": "", "description": ""}
    })


def save_session_plan(sid, plan):
    p = get_session_plan_path(sid)
    p.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return plan


def is_port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def find_free_port(start_port):
    port = start_port + 1
    while is_port_in_use(port):
        port += 1
    return port


def resolve_port(preferred_port):
    return preferred_port if not is_port_in_use(preferred_port) else find_free_port(preferred_port)


def get_available_languages():
    langs = []
    if LANG_DIR.exists():
        for f in sorted(LANG_DIR.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                langs.append({"code": data.get("language_code", f.stem), "name": data.get("name", f.stem.upper()), "file": f.name})
            except Exception:
                pass
    return langs or [{"code": "de", "name": "Deutsch", "file": "de.json"}]


def load_language_config(lang_code):
    lang_file = LANG_DIR / f"{lang_code}.json"
    if not lang_file.exists():
        lang_file = LANG_DIR / "de.json"
    return json.loads(lang_file.read_text(encoding="utf-8")) if lang_file.exists() else DEFAULT_DE_LANG
