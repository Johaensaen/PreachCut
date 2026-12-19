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
    "verse_template_file": "",
    "thumbnail_template_file": "",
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


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def resolve_ffmpeg():
    try:
        import imageio_ffmpeg
        ff_path = imageio_ffmpeg.get_ffmpeg_exe()
        if ff_path and Path(ff_path).exists():
            return ff_path
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    return found or "ffmpeg"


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
    best_end, best_dist = None, 9999.0
    for w in window_words:
        cleaned_w = re.sub(r"[^\w]", "", str(w.get("word", "")).lower())
        if cleaned_w == target_tok:
            w_end = float(w.get("end", default_mid_sec))
            dist = abs(w_end - default_mid_sec)
            if dist < best_dist:
                best_dist, best_end = dist, w_end
    if best_end is not None and (start_sec + 1.5) < best_end < (end_sec - 1.5):
        return round(best_end, 1)
    return default_mid_sec


def split_scripture_for_short(ref_label, text, start_sec, end_sec, max_chars=115, word_objs=None):
    clean_ref = (ref_label or "Bibelstelle").strip()
    clean_txt = " ".join((text or "").split()).strip()
    start_f = round(float(start_sec or 0.0), 1)
    end_f = round(float(end_sec or (start_f + 20.0)), 1)
    if not clean_txt or len(clean_txt) <= max_chars:
        return [{"part_label": clean_ref, "start_sec": start_f, "end_sec": end_f, "text": clean_txt or clean_ref}]
    mid_candidates = [m.end() for m in re.finditer(r"[.;!?]\s+|[,;–—]\s+", clean_txt)]
    center = len(clean_txt) // 2
    split_idx = min(mid_candidates, key=lambda idx: abs(idx - center)) if mid_candidates else (clean_txt.rfind(" ", 0, center) or center)
    part1_txt, part2_txt = clean_txt[:split_idx].strip(), clean_txt[split_idx:].strip()
    if not part1_txt or not part2_txt:
        return [{"part_label": clean_ref, "start_sec": start_f, "end_sec": end_f, "text": clean_txt}]
    dur = max(2.0, end_f - start_f)
    linear_mid = round(start_f + dur * (len(part1_txt) / max(1, len(part1_txt) + len(part2_txt))), 1)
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
    return load_json_safe(get_session_plan_path(sid), {
        "session_id": sid,
        "trim": {"start_sec": 0.0, "end_sec": None, "source": "manual"},
        "segments": [],
        "short_candidates": [],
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


def find_refs(words, lang_config, custom_tags=None):
    single = lang_config.get("single_books", {})
    toks = [(m.group().lower(), t, wi) for wi, (t, w) in enumerate(words) for m in re.finditer(r"\d+|[^\W\d_]+|[,:–-]", w)]
    found, i = [], 0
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
        return (float((gray > 200).mean()) > 0.22 and float((edges > 0).mean()) > 0.04) or (float((edges > 0).mean()) > 0.09 and w > 0 and h > 0)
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
        dhash = "".join("1" if v else "0" for v in (resized[:, 1:] > resized[:, :-1]).flatten())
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
    return sum(1 for a, b in zip(h1, h2) if a == b) / len(h1)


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
    return reasons or ["threshold_mismatch_or_new_layout"]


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
            rows.append(([f["bright_ratio"], f["edge_density"], f["mean_luma"], f["laplacian_var"]], float(obj["label"])))
        except Exception:
            continue
    if len(rows) < min_samples:
        return
    w, b = [1.5, 4.0, 0.5, 0.2], -1.2
    for _ in range(epochs):
        for x, y in rows:
            z = b + sum(wi * xi for wi, xi in zip(w, x))
            err = (1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))) - y
            for i in range(len(w)):
                w[i] -= lr * err * x[i]
            b -= lr * err
    SLIDE_MODEL_FILE.write_text(json.dumps({"weights": w, "bias": b, "samples": len(rows)}, indent=2), encoding="utf-8")


def record_slide_feedback(video_path, timestamp_sec, label, reason=""):
    feats = compute_slide_features_extended(video_path, timestamp_sec) if video_path else None
    if not feats:
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"t": float(timestamp_sec), "label": int(bool(label)), "reason": reason, "features": {k: v for k, v in feats.items() if k != "dhash"}}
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
        fps.append({"t": float(timestamp_sec), "dhash": feats["dhash"], "source_image": Path(slide_image_path).name if slide_image_path else "", "reasons": reasons})
        SLIDE_FINGERPRINTS_FILE.write_text(json.dumps(fps[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
    report = load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}})
    event = {"t": float(timestamp_sec), "label": int(bool(label)), "reasons": reasons, "best_fingerprint_similarity": round(best_sim, 3), "features": {k: v for k, v in feats.items() if k != "dhash"}}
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
    weights, bias = model_data.get("weights"), model_data.get("bias")
    if not weights or bias is None:
        return False
    x = [feats["bright_ratio"], feats["edge_density"], feats["mean_luma"], feats["laplacian_var"]]
    z = float(bias) + sum(float(w) * float(xi) for w, xi in zip(weights, x))
    return (1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))) >= 0.65


def find_overlapping_shorts(plan, start_sec, end_sec):
    affected = []
    for cand in (plan.get("short_candidates") or []):
        c_start, c_end = float(cand.get("start_sec", 0.0)), float(cand.get("end_sec", cand.get("start_sec", 0.0)))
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
        width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if total_frames <= 0 or width <= 0:
            cap.release()
            return False
        face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        start_f, end_f = int(total_frames * 0.08), int(total_frames * 0.92)
        step = max(1, (end_f - start_f) // 35)
        best_score, best_frame, fallback_frame = -1.0, None, None
        for idx, frame_no in enumerate(range(start_f, end_f, step)):
            if job and job.get("state") == "cancelled":
                cap.release()
                return False
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            if fallback_frame is None and idx == 15:
                fallback_frame = frame.copy()
            small = cv2.resize(frame, (640, max(1, int(height * (640.0 / width)))))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharpness = cv2.Laplacian(gray, cv2.CV_64F).var()
            faces = face_cascade.detectMultiScale(gray, 1.15, 5, minSize=(40, 40))
            score = sharpness * (1.5 if len(faces) > 0 else 0.5)
            if score > best_score:
                best_score, best_frame = score, frame.copy()
        cap.release()
        chosen = best_frame if best_frame is not None else fallback_frame
        if chosen is not None:
            cv2.imwrite(str(output_image_path), chosen, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            return True
        return False
    except Exception:
        return False


def extract_template_text(template_path):
    ext = template_path.suffix.lower()
    if ext == ".docx":
        from docx import Document
        doc = Document(str(template_path))
        return "\n".join([p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()][:8])
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(template_path))
        return " ".join((page.extract_text() or "").strip() for page in reader.pages[:2])[:260]
    return ""


def wrap_text_lines(draw, text, font, max_width, max_lines=5):
    words = (text or "").split()
    if not words:
        return []
    lines, current = [], words[0]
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
    job, ui_lang, sid = JOBS[p["jid"]], p.get("ui_lang", "de"), p["sid"]
    d = WORK / sid
    OUT.mkdir(exist_ok=True)
    brand = get_brand()
    try:
        job["msg"], job["pct"] = get_msg(ui_lang, "thumb_building"), 15
        best_scene = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        if not best_scene.exists():
            v_files = list(d.glob("video.*"))
            if v_files:
                extract_best_thumbnail(v_files[0], best_scene, job=job)
        from PIL import Image, ImageDraw, ImageFont, ImageOps
        bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
        primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
        secondary_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
        fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
        canvas = Image.new("RGB", (1280, 720), bg_rgb)
        draw = ImageDraw.Draw(canvas)
        speaker_box = (48, 64, 620, 656)
        draw.rounded_rectangle(speaker_box, radius=24, fill=(30, 41, 59), outline=primary_rgb, width=3)
        if best_scene.exists():
            sp_img = ImageOps.fit(Image.open(str(best_scene)).convert("RGB"), (560, 580), method=Image.Resampling.LANCZOS)
            canvas.paste(sp_img, (54, 70))
        tpl_path = None
        if p.get("template_file") and (d / Path(p["template_file"]).name).exists():
            tpl_path = d / Path(p["template_file"]).name
        elif brand.get("thumbnail_template_file") and (BASE / brand["thumbnail_template_file"]).exists():
            tpl_path = BASE / brand["thumbnail_template_file"]
        template_note = ""
        if tpl_path:
            if tpl_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
                tpl_img = ImageOps.fit(Image.open(str(tpl_path)).convert("RGB"), (568, 580), method=Image.Resampling.LANCZOS)
                canvas.paste(tpl_img, (658, 70))
            else:
                template_note = extract_template_text(tpl_path)
        if not template_note:
            panel_box = (652, 64, 1232, 656)
            draw.rounded_rectangle(panel_box, radius=24, fill=(23, 32, 50), outline=secondary_rgb, width=2)
        try:
            title_font = ImageFont.truetype("arialbd.ttf", 48)
            body_font = ImageFont.truetype("arial.ttf", 24)
            badge_font = ImageFont.truetype("arialbd.ttf", 18)
        except Exception:
            title_font = body_font = badge_font = ImageFont.load_default()
        logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
        if logo_path:
            logo_img = Image.open(str(logo_path)).convert("RGBA")
            logo_img.thumbnail((140, 56))
            canvas.paste(logo_img, (1070, 86), logo_img if logo_img.mode == "RGBA" else None)
        church_badge = (brand.get("church_name") or "PREACHCUT").upper()[:24]
        draw.rounded_rectangle((684, 96, 920, 132), radius=8, fill=primary_rgb)
        draw.text((700, 103), church_badge, fill=fg_rgb, font=badge_font)
        y = 160
        for line in wrap_text_lines(draw, (p.get("thumb_title") or "Predigt").strip(), title_font, 516):
            draw.text((684, y), line, fill=fg_rgb, font=title_font)
            y += 60
        if template_note:
            y += 18
            for line in wrap_text_lines(draw, template_note, body_font, 516):
                draw.text((684, y), line, fill=(203, 213, 225), font=body_font)
                y += 34
        out_custom = OUT / "Sermon_Thumbnail_Custom.jpg"
        canvas.save(str(out_custom), format="JPEG", quality=95)
        if not best_scene.exists():
            shutil.copy(str(out_custom), str(best_scene))
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "thumb_done"), thumbnail=out_custom.name)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def render_brand_short_overlay_image(part_label, verse_text, out_path):
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    brand = get_brand()
    verse_tpl = BASE / brand["verse_template_file"] if brand.get("verse_template_file") and (BASE / brand["verse_template_file"]).exists() else None
    if verse_tpl:
        img = ImageOps.fit(Image.open(str(verse_tpl)).convert("RGB"), (1080, 1920), method=Image.Resampling.LANCZOS)
    else:
        img = Image.new("RGB", (1080, 1920), hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42)))
    draw = ImageDraw.Draw(img)
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    try:
        ref_font = ImageFont.truetype("arialbd.ttf", 46)
        verse_font = ImageFont.truetype("arial.ttf", 52)
        sub_font = ImageFont.truetype("arialbd.ttf", 28)
    except Exception:
        ref_font = verse_font = sub_font = ImageFont.load_default()
    draw.rounded_rectangle((80, 260, 1000, 1660), radius=36, fill=(24, 34, 54), outline=primary_rgb, width=4)
    draw.text((130, 320), (part_label or "").strip(), fill=accent_rgb, font=ref_font)
    draw.line((130, 395, 950, 395), fill=primary_rgb, width=3)
    y = 450
    for line in wrap_text_lines(draw, verse_text or "", verse_font, 820, max_lines=10):
        draw.text((130, y), line, fill=fg_rgb, font=verse_font)
        y += 72
    logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
    if logo_path:
        logo_img = Image.open(str(logo_path)).convert("RGBA")
        logo_img.thumbnail((220, 90))
        img.paste(logo_img, (130, 1520), logo_img if logo_img.mode == "RGBA" else None)
    elif brand.get("church_name"):
        draw.text((130, 1560), brand["church_name"].strip(), fill=accent_rgb, font=sub_font)
    img.save(str(out_path), format="JPEG", quality=92)


def derive_topic_from_segments(segments, fallback_prompt="", church_name="Predigt"):
    refs, snippets = [], []
    for seg in (segments or [])[:8]:
        ref = (seg.get("ref") or "").strip()
        if ref and not ref.lower().startswith("tag:") and ref not in refs:
            refs.append(ref)
        txt = " ".join((seg.get("text") or "").split())
        if txt:
            snippets.append(txt)
    if refs:
        return f"{', '.join(refs[:2])} – Predigt"
    if snippets:
        words = [w for w in snippets[0].split() if w.lower() not in ("merksatz", "punkt", "gedanke", "tag")][:7]
        if words:
            return " ".join(words)
    return church_name


def build_youtube_assist(p):
    title_seed = (p.get("title") or "").strip()
    prompt = (p.get("prompt") or "").strip()
    custom_note = (p.get("custom_addition") or "").strip()
    ui_lang = p.get("ui_lang", "de")
    brand = get_brand()
    base_topic = title_seed or ("Predigt & Impulse" if ui_lang == "de" else "Sermon & Takeaways")
    suggestions = [
        f"{base_topic} | Predigt & Merksätze",
        f"Warum {base_topic} heute zählt",
        f"{base_topic} – Klarer Glaube im Alltag"
    ] if ui_lang != "en" else [
        f"{base_topic} | Sermon & Key Takeaways",
        f"Why {base_topic} Matters Today",
        f"{base_topic} – Practical Faith for Everyday Life"
    ]
    desc_parts = [prompt] if prompt else [f"Predigt zum Thema {base_topic}."]
    if custom_note:
        desc_parts.append(custom_note)
    links = [x for x in (brand.get("website_url"), brand.get("instagram_url")) if x]
    if links:
        desc_parts.append("\n".join(links))
    return {"ok": True, "title_suggestions": suggestions[:3], "description": "\n\n".join(desc_parts)}


def probe(f):
    t = subprocess.run([FF, "-i", str(f)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    return (int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 5)


def run_ffmpeg_with_logging(cmd, job, desc, start_pct, end_pct, total_duration=None):
    if job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    job["msg"], job["pct"] = desc, start_pct
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in process.stdout:
        if job.get("state") == "cancelled":
            process.terminate()
            raise InterruptedError("Cancelled")
        m = re.search(r"time=(\d+):(\d+):([\d.]+)", line.strip())
        if m and total_duration and total_duration > 0:
            cur_sec = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
            job["pct"] = start_pct + int((end_pct - start_pct) * min(1.0, cur_sec / total_duration))
    ret = process.wait()
    if ret != 0:
        raise RuntimeError(f"{desc} failed with exit code {ret}")
    job["pct"] = end_pct


def analyze(p):
    job, d, sid = JOBS[p["jid"]], WORK / p["sid"], p["sid"]
    lang_code, ui_lang = p.get("language", "de"), p.get("ui_lang", "de")
    lang_config = load_language_config(lang_code)
    max_chars = int(get_brand().get("short_overlay", {}).get("max_chars_per_part", 115))
    try:
        words_file = d / "words.json"
        if words_file.exists() and not p.get("force_retranscribe", False):
            all_word_objs = json.loads(words_file.read_text(encoding="utf-8"))
            words = [(w["start"], w["word"]) for w in all_word_objs]
        else:
            check_whisper_av_compatibility()
            from faster_whisper import WhisperModel
            job["msg"] = get_msg(ui_lang, "loading_model", lang=lang_code.upper())
            try:
                model = WhisperModel("base", device="cuda", compute_type="float16")
            except Exception:
                model = WhisperModel("base", device="cpu", compute_type="int8")
            video_path = next(d.glob("video.*"))
            segs, info = model.transcribe(str(video_path), language=lang_config.get("whisper_language", lang_code), vad_filter=True, word_timestamps=True)
            words, all_word_objs = [], []
            for sg in segs:
                if job.get("state") == "cancelled":
                    return
                for w in (sg.words or []):
                    wt = w.word.strip()
                    words.append((w.start, wt))
                    all_word_objs.append({"start": w.start, "end": w.end, "word": wt})
                job["pct"] = min(99, round(100 * sg.end / max(info.duration, 1)))
                job["msg"] = get_msg(ui_lang, "detecting", min=int(sg.end // 60), total=int(info.duration // 60))
            words_file.write_text(json.dumps(all_word_objs, ensure_ascii=False), encoding="utf-8")

        raw_refs = find_refs(words, lang_config, p.get("custom_tags", ""))
        video_path = next(d.glob("video.*"), None)
        plan = load_session_plan(sid)
        segments, candidates = [], []
        for idx, r in enumerate(raw_refs):
            t_val = float(r.get("t", 0.0))
            has_slide = detect_slide_in_video_calibrated(video_path, t_val) if video_path else False
            parts = split_scripture_for_short(r.get("ref"), r.get("text"), t_val, t_val + 25.0, max_chars=max_chars, word_objs=all_word_objs)
            segments.append({"id": f"seg_{idx+1}", "ref": r.get("ref"), "t": t_val, "text": r.get("text"), "slide_present_in_video": has_slide, "parts": parts})
            for p_idx, part in enumerate(parts):
                candidates.append({
                    "id": f"cand_{idx+1}_{p_idx+1}", "label": part["part_label"], "text": part["text"],
                    "start_sec": part["start_sec"], "end_sec": part["end_sec"],
                    "use_brand_overlay": has_slide, "selected": p_idx == 0 and idx == 0
                })
        plan["segments"], plan["short_candidates"] = segments, candidates
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), refs=raw_refs, session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92):
    clip_start = float(chosen_cand["start_sec"]) if chosen_cand else min(60.0, max(0.0, total_dur * 0.2))
    clip_dur = min(60.0, max(5.0, total_dur - clip_start))
    if chosen_cand and chosen_cand.get("use_brand_overlay"):
        overlay_img = d / Path(chosen_cand["patched_slide_file"]).name if chosen_cand.get("patched_slide_file") else (d / "short_brand_layer.jpg")
        if not overlay_img.exists():
            render_brand_short_overlay_image(chosen_cand.get("label", ""), chosen_cand.get("text", ""), overlay_img)
        cmd = [FF, "-y", "-loop", "1", "-framerate", "25", "-t", f"{clip_dur}", "-i", str(overlay_img), "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", str(out_short)]
    else:
        cmd = [FF, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-vf", "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920,setsar=1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", str(out_short)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_short"), start_pct, end_pct, total_duration=clip_dur)


def render_short_only_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        if p.get("short_candidates") is not None:
            plan["short_candidates"] = p["short_candidates"]
            save_session_plan(sid, plan)
        candidates = plan.get("short_candidates") or []
        chosen = p.get("candidate") or next((c for c in candidates if c.get("selected")), candidates[0] if candidates else None)
        out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
        render_short_clip(src, d, out_short, chosen, probe(src), job, ui_lang, 15, 98)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[out_short.name], session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def apply_long_slide_overlay_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    try:
        src_long = OUT / "Sermon_Longversion_16x9.mp4"
        if not src_long.exists():
            raise FileNotFoundError("Sermon_Longversion_16x9.mp4 fehlt noch.")
        start_sec = max(0.0, float(p.get("start_sec", 0.0)))
        end_sec = max(start_sec + 1.0, float(p.get("end_sec", start_sec + 15.0)))
        slide_img = d / Path(p.get("slide_file", "")).name if p.get("slide_file") else (d / "long_slide_overlay.jpg")
        if not slide_img.exists():
            render_brand_short_overlay_image(p.get("ref") or "Folie", p.get("text") or "", slide_img)
        tmp_out = OUT / "Sermon_Longversion_16x9_patched.mp4"
        vf = f"[1:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=rgba[ov];[0:v][ov]overlay=0:0:enable='between(t,{start_sec},{end_sec})'[vout]"
        cmd = [FF, "-y", "-i", str(src_long), "-loop", "1", "-i", str(slide_img), "-filter_complex", vf, "-map", "[vout]", "-map", "0:a?", "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-c:a", "copy", "-movflags", "+faststart", str(tmp_out)]
        run_ffmpeg_with_logging(cmd, job, "Blende fehlende Folie in 16:9 ein...", 15, 70, total_duration=end_sec - start_sec)
        shutil.move(str(tmp_out), str(src_long))
        src_video = next(d.glob("video.*"), None)
        diag_event = update_slide_fingerprints_and_report(src_video, start_sec, 1, slide_image_path=slide_img)
        overlapping = find_overlapping_shorts(plan, start_sec, end_sec)
        affected_ids = {item["candidate"]["id"] for item in overlapping}
        short_rerendered = False
        if affected_ids:
            for cand in (plan.get("short_candidates") or []):
                if cand.get("id") in affected_ids:
                    cand["use_brand_overlay"], cand["patched_slide_file"] = True, slide_img.name
            if not pause_for_checkpoints or p.get("auto_rerender_short", False):
                chosen = next((c for c in (plan.get("short_candidates") or []) if c.get("id") in affected_ids and c.get("selected")), overlapping[0]["candidate"])
                render_short_clip(src_video, d, OUT / "Sermon_Highlight_Short_9x16.mp4", chosen, probe(src_video), job, ui_lang, 72, 96)
                short_rerendered = True
        plan.setdefault("long_slide_overlays", []).append({"start_sec": start_sec, "end_sec": end_sec, "ref": p.get("ref", ""), "file": slide_img.name, "affected_short_ids": sorted(affected_ids), "short_rerendered": short_rerendered, "diagnostics": diag_event})
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[src_long.name], session_plan=plan, overlapping_shorts=overlapping, short_rerendered=short_rerendered, diagnostics=diag_event)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def process(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        trim_start = max(0.0, float(p.get("trim_start", plan.get("trim", {}).get("start_sec", 0.0)) or 0.0))
        trim_end = min(total_dur, float(p["trim_end"])) if p.get("trim_end") is not None else total_dur
        active_dur = max(1.0, trim_end - trim_start)
        out_main, out_short, out_thumb = OUT / "Sermon_Longversion_16x9.mp4", OUT / "Sermon_Highlight_Short_9x16.mp4", OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        fit_full = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
        enc_fast = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
        run_ffmpeg_with_logging([FF, "-y", "-ss", f"{trim_start}", "-t", f"{active_dur}", "-i", str(src), "-vf", fit_full, "-r", "25"] + enc_fast + [str(out_main)], job, get_msg(ui_lang, "rendering_split"), 10, 74, total_duration=active_dur)
        candidates = plan.get("short_candidates") or []
        chosen_cand = next((c for c in candidates if c.get("selected")), candidates[0] if candidates else None)
        render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, 76, 92)
        has_thumb = extract_best_thumbnail(src, out_thumb, job=job)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[out_main.name, out_short.name], thumbnail=out_thumb.name if has_thumb else None)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def run_agent_workflow_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    words_file = d / "words.json"
    try:
        src = next(d.glob("video.*"), None)
        if src and (not words_file.exists() or not plan.get("segments")):
            analyze_jid = p["jid"] + "_a"
            JOBS[analyze_jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "loading_model", lang=p.get("language", "de").upper()), "files": [], "refs": []}
            analyze({"sid": sid, "jid": analyze_jid, "ui_lang": ui_lang, "language": p.get("language", "de"), "custom_tags": p.get("custom_tags") or "Merksatz, Punkt, Gedanke"})
            plan = load_session_plan(sid)
        slide_hits = [s for s in (plan.get("segments") or []) if s.get("slide_present_in_video")]
        slides_detected = len(slide_hits) > 0
        if src:
            dur = probe(src)
            plan["trim"] = {"start_sec": 15.0 if dur > 90 else 0.0, "end_sec": max(10.0, dur - 10.0) if dur > 90 else dur, "source": "agent"}
        brand = get_brand()
        topic = derive_topic_from_segments(plan.get("segments"), church_name=brand.get("church_name") or "Predigt")
        yt_assist = build_youtube_assist({"ui_lang": ui_lang, "title": topic, "prompt": p.get("prompt") or "", "custom_addition": p.get("custom_addition") or ""})
        plan["youtube"]["title_suggestions"] = yt_assist["title_suggestions"]
        plan["youtube"]["title"] = yt_assist["title_suggestions"][0]
        plan["youtube"]["description"] = yt_assist["description"]
        plan["slides_check"] = {"slides_detected": slides_detected, "needs_slide_intervention": bool(src) and not slides_detected, "notice": "Folien im Video erkannt." if slides_detected else "Keine Folien im Video erkannt – Gemeinde-Layer kann beim Short einzeln umgeschaltet werden."}
        save_session_plan(sid, plan)
        if src:
            render_jid = p["jid"] + "_r"
            JOBS[render_jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "starting_render"), "files": [], "refs": []}
            process({"sid": sid, "jid": render_jid, "ui_lang": ui_lang, "trim_start": plan["trim"]["start_sec"], "trim_end": plan["trim"]["end_sec"]})
        thumb_jid = p["jid"] + "_t"
        JOBS[thumb_jid] = {"state": "run", "pct": 10, "msg": get_msg(ui_lang, "thumb_building"), "files": [], "refs": []}
        generate_custom_thumbnail_job({"sid": sid, "jid": thumb_jid, "ui_lang": ui_lang, "thumb_title": plan["youtube"]["title"]})
        send_completion_email(f"PreachCut fertig: {plan['youtube']['title']}", f"Session {sid} abgeschlossen.")
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "agent_done"), session_plan=plan, pause_for_checkpoints=bool(pause_for_checkpoints))
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def get_youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    creds = Credentials.from_authorized_user_file(str(YT_TOKEN_FILE), YT_SCOPES) if YT_TOKEN_FILE.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(YT_CLIENT_SECRET), YT_SCOPES)
            creds = flow.run_local_server(port=0)
        YT_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def upload_to_youtube_job(p):
    job, ui_lang = JOBS[p["jid"]], p.get("ui_lang", "de")
    try:
        youtube = get_youtube_service()
        from googleapiclient.http import MediaFileUpload
        video_path = OUT / p.get("file", "Sermon_Longversion_16x9.mp4")
        body = {"snippet": {"title": (p.get("title") or "Predigt")[:100], "description": p.get("description", ""), "categoryId": "22"}, "status": {"privacyStatus": p.get("privacy_status", "unlisted"), "selfDeclaredMadeForKids": False}}
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=4 * 1024 * 1024)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                job["pct"] = 25 + int(status.progress() * 60)
        video_id = response.get("id")
        thumb_path = OUT / Path(p.get("thumbnail_file") or "Sermon_Thumbnail_Custom.jpg").name
        if thumb_path.exists() and video_id:
            youtube.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")).execute()
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "yt_done"), youtube_url=f"https://youtu.be/{video_id}" if video_id else None)
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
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
        if path == "/api/languages":
            return self.send(json.dumps(get_available_languages()).encode())
        if path == "/api/health":
            return self.send(json.dumps(get_missing_files_report(), ensure_ascii=False).encode("utf-8"))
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
        if path == "/api/slide-diagnostics":
            return self.send(json.dumps({
                "report": load_json_safe(SLIDE_DIAG_REPORT_FILE, {"events": [], "reason_counts": {}}),
                "weights": load_json_safe(SLIDE_MODEL_FILE, {}),
                "fingerprints_count": len(load_json_safe(SLIDE_FINGERPRINTS_FILE, []))
            }, ensure_ascii=False, indent=2).encode("utf-8"))
        if path.startswith("/status/"):
            return self.send(json.dumps(JOBS.get(path[8:], {"state": "error", "msg": "Unknown"})).encode())
        f = OUT / Path(path).name
        if (path.startswith("/output/") or path.startswith("/fertig/")) and f.exists():
            ctype = "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else "video/mp4"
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
                self.end_headers()
                return
            n = int(self.headers.get("Content-Length", "0"))
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with open(dest_path, "wb") as f:
                while n > 0:
                    c = self.rfile.read(min(n, 1 << 20))
                    if not c: break
                    f.write(c); n -= len(c)
            return self.send(json.dumps({"ok": True, "saved_as": rel_display}, ensure_ascii=False).encode("utf-8"))
        _, _, sid, name = parsed.path.split("/", 3)
        clean = lambda x: re.sub(r"[^\w.\-]", "_", Path(x).name)
        d = WORK / clean(sid); d.mkdir(parents=True, exist_ok=True)
        n = int(self.headers["Content-Length"])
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
        raw_len = int(self.headers.get("Content-Length", "0"))
        p = json.loads(self.rfile.read(raw_len).decode("utf-8")) if raw_len > 0 else {}
        if path == "/api/generate-missing":
            return self.send(json.dumps({"ok": True, "created": generate_missing_files(p.get("ids"))}).encode())
        if path == "/api/settings":
            return self.send(json.dumps({"ok": True, "settings": save_settings(p.get("settings") or p)}).encode())
        if path == "/api/brand":
            return self.send(json.dumps({"ok": True, "brand": save_brand(p.get("brand") or p)}).encode())
        if path == "/api/network-mode":
            enabled = bool(p.get("lan_access_enabled", False))
            save_settings({"lan_access_enabled": enabled})
            return self.send(json.dumps({"ok": True, "lan_access_enabled": enabled, "restart_required": True}).encode())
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
        fn, msg_key = targets.get(path, (process, "starting_render"))
        jid = p.get("jid") or (p["sid"] + "_job")
        p["jid"] = jid
        JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, msg_key, lang=p.get("language", "de").upper()), "files": [], "refs": []}
        threading.Thread(target=fn, args=(p,), daemon=True).start()
        self.send(b'{"ok":true}')


def main():
    global FF
    ensure_dirs()
    FF = resolve_ffmpeg()
    port = resolve_port(DEFAULT_PORT)
    lan_enabled = os.environ.get("PREACHCUT_HOST") == "0.0.0.0" or bool(get_settings().get("lan_access_enabled", False))
    bind_host = "0.0.0.0" if lan_enabled else "127.0.0.1"
    WORK.mkdir(exist_ok=True); OUT.mkdir(exist_ok=True)
    srv = ThreadingHTTPServer((bind_host, port), H)
    url = f"http://127.0.0.1:{port}"
    print(f"\nPreachCut running on {bind_host}:{port} ({url})")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    main()
