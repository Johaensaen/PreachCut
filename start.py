#!/usr/bin/env python3
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parent
VENV, WORK, OUT = BASE / ".venv", BASE / "work", BASE / "output"
LANG_DIR = BASE / "languages"
DEFAULT_PORT = 8766
JOBS, FF = {}, "ffmpeg"

YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
YT_CLIENT_SECRET = BASE / "client_secret.json"
YT_TOKEN_FILE = BASE / "youtube_token.json"

DEFAULT_REQUIREMENTS = """numpy<2
imageio-ffmpeg
faster-whisper
av
gpt4all
opencv-python-headless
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
        "rendering_split": "Rendere Split-Screen Langversion...",
        "conv_intro": "Konvertiere Intro",
        "conv_outro": "Konvertiere Outro",
        "concat": "Füge Intro, Predigt & Outro zusammen",
        "rendering_short": "Rendere Social Media Short...",
        "extracting_thumb": "Suche beste Thumbnail-Szene...",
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
        "rendering_split": "Rendering split-screen long version...",
        "conv_intro": "Converting Intro",
        "conv_outro": "Converting Outro",
        "concat": "Concatenating Intro, Sermon & Outro",
        "rendering_short": "Rendering Social Media Short...",
        "extracting_thumb": "Finding best thumbnail scene...",
        "yt_connecting": "Connecting to YouTube...",
        "yt_uploading": "Uploading video to YouTube...",
        "yt_thumb": "Setting YouTube thumbnail...",
        "yt_done": "YouTube upload complete!"
    }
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
            "target_display": "Projektordner / client_secret.json",
            "can_generate": False,
            "google_url": "https://console.cloud.google.com/apis/credentials",
            "desc_de": "Wird für den direkten YouTube-Upload benötigt. In der Google Cloud Console einen OAuth-Client (Desktop-App) erstellen, YouTube Data API v3 aktivieren und die JSON hierher ziehen.",
            "desc_en": "Required for direct YouTube uploads. Create an OAuth client (Desktop app) in Google Cloud Console, enable YouTube Data API v3, and drop the JSON file here."
        })

    req_path = BASE / "requirements.txt"
    if not req_path.exists():
        missing.append({
            "id": "requirements",
            "name": "requirements.txt",
            "target_display": "Projektordner / requirements.txt",
            "can_generate": True,
            "google_url": None,
            "desc_de": "Liste der benötigten Python-Pakete für Video-, Audio- und YouTube-Funktionen.",
            "desc_en": "List of Python dependencies required for video, audio, and YouTube features."
        })

    de_lang_path = LANG_DIR / "de.json"
    if not de_lang_path.exists():
        missing.append({
            "id": "lang_de",
            "name": "de.json",
            "target_display": "Projektordner / languages / de.json",
            "can_generate": True,
            "google_url": None,
            "desc_de": "Sprach- und Bibelstellen-Konfiguration für deutsche Predigten.",
            "desc_en": "Language and scripture configuration for German sermons."
        })

    return {
        "ok": len(missing) == 0,
        "missing": missing
    }


def generate_missing_files(file_ids=None):
    created = []
    wanted = set(file_ids) if file_ids else None

    def should_create(item_id):
        return wanted is None or item_id in wanted

    if should_create("requirements"):
        req_path = BASE / "requirements.txt"
        if not req_path.exists():
            req_path.write_text(DEFAULT_REQUIREMENTS, encoding="utf-8")
            created.append("requirements.txt")

    if should_create("lang_de"):
        LANG_DIR.mkdir(parents=True, exist_ok=True)
        de_lang_path = LANG_DIR / "de.json"
        if not de_lang_path.exists():
            de_lang_path.write_text(json.dumps(DEFAULT_DE_LANG, ensure_ascii=False, indent=2), encoding="utf-8")
            created.append("languages/de.json")

    return created


def resolve_drop_destination(filename):
    safe_name = Path(filename or "").name
    lower = safe_name.lower()

    if not safe_name:
        return None, None

    if "client_secret" in lower and lower.endswith(".json"):
        dest = BASE / "client_secret.json"
        return dest, "client_secret.json"

    if lower == "requirements.txt":
        dest = BASE / "requirements.txt"
        return dest, "requirements.txt"

    if lower == "favicon.png":
        dest = BASE / "favicon.png"
        return dest, "favicon.png"

    if lower.endswith(".json") and len(safe_name) <= 32 and re.match(r"^[a-zA-Z0-9_\-]+\.json$", safe_name):
        LANG_DIR.mkdir(parents=True, exist_ok=True)
        dest = LANG_DIR / safe_name
        return dest, f"languages/{safe_name}"

    return None, None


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
                with open(f, "r", encoding="utf-8") as lf:
                    data = json.load(lf)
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
        with open(lang_file, "r", encoding="utf-8") as lf:
            return json.load(lf)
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
        if book:
            text = " ".join(x for _, x in words[max(wi - 5, 0):wi + 14])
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
                text = " ".join(x for _, x in words[max(wi - 3, 0):wi + 12])
                if not any(f["ref"] == ref_label and abs(f["t"] - t) < 15 for f in found):
                    found.append({"t": round(max(t - 0.5, 0), 1), "ref": ref_label, "text": text})

    found.sort(key=lambda x: x["t"])
    return found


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
    lang_code = p.get("language", "de")
    ui_lang = p.get("ui_lang", "de")
    custom_tags = p.get("custom_tags", "")
    lang_config = load_language_config(lang_code)
    whisper_lang = lang_config.get("whisper_language", lang_code)
    hint = lang_config.get("hint", "")

    try:
        words_file = d / "words.json"
        if words_file.exists() and not p.get("force_retranscribe", False):
            job["msg"] = get_msg(ui_lang, "loading_prev")
            job["pct"] = 50
            with open(words_file, "r", encoding="utf-8") as wf:
                all_word_objs = json.load(wf)
            words = [(w["start"], w["word"]) for w in all_word_objs]
            if job.get("state") == "cancelled":
                return
            job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), refs=find_refs(words, lang_config, custom_tags))
            return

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

        with open(words_file, "w", encoding="utf-8") as wf:
            json.dump(all_word_objs, wf, ensure_ascii=False)

        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), refs=find_refs(words, lang_config, custom_tags))
    except Exception as e:
        if job.get("state") != "cancelled":
            traceback.print_exc()
            job.update(state="error", msg=str(e))


def process(p):
    sid, job, d = p["sid"], JOBS[p["jid"]], WORK / p["sid"]
    ui_lang = p.get("ui_lang", "de")
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        out_main = OUT / "Sermon_Longversion_16x9.mp4"
        out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
        out_thumb = OUT / "Sermon_Thumbnail_Best_Scene.jpg"

        intro_file = list(d.glob("intro.*"))
        outro_file = list(d.glob("outro.*"))
        has_intro, has_outro = len(intro_file) > 0, len(outro_file) > 0

        job["msg"] = get_msg(ui_lang, "starting_render")
        job["pct"] = 5

        items = p.get("items", [])
        slides = []
        for i in items:
            if i.get("file"):
                fpath = d / i["file"]
                if fpath.exists():
                    slides.append((fpath, max(float(i["t"]), 0), min(float(i["t"]) + float(i["d"]), total_dur), i.get("side", "right")))

        fit_full = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
        fit_half = "scale=960:1080:force_original_aspect_ratio=decrease,pad=960:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
        enc_fast = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]

        predigt_temp = d / "temp_sermon.mp4"

        if slides:
            cmd = [FF, "-y", "-hide_banner", "-i", str(src)]
            for f, _, _, _ in slides:
                cmd += ["-loop", "1", "-framerate", "25", "-t", f"{total_dur}", "-i", str(f)]

            parts = [f"[0:v]{fit_full},fps=25[bg]", f"[0:v]{fit_half},fps=25[speaker_half]"]
            for k, _ in enumerate(slides):
                parts.append(f"[{k + 1}:v]{fit_half},fps=25[slide_half_{k}]")
                parts.append(f"[{k + 1}:v]{fit_full},fps=25[slide_full_{k}]")

            cur = "bg"
            for k, (_, a, b, side) in enumerate(slides):
                if side == "left":
                    parts.append(f"[{cur}][slide_half_{k}]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[ov1_{k}]")
                    parts.append(f"[ov1_{k}][speaker_half]overlay=960:0:enable='between(t,{a:.2f},{b:.2f})'[v{k}]")
                elif side == "fullscreen":
                    parts.append(f"[{cur}][slide_full_{k}]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[v{k}]")
                else:
                    parts.append(f"[{cur}][speaker_half]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[ov1_{k}]")
                    parts.append(f"[ov1_{k}][slide_half_{k}]overlay=960:0:enable='between(t,{a:.2f},{b:.2f})'[v{k}]")
                cur = f"v{k}"
            parts.append(f"[{cur}]null[out]")

            cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-map", "0:a?"] + enc_fast + [str(predigt_temp)]
            run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_split"), 10, 52, total_duration=total_dur)
        else:
            predigt_temp = src

        if has_intro or has_outro:
            concat_list = d / "concat.txt"
            with open(concat_list, "w") as cl:
                if has_intro:
                    intro_conv = d / "intro_conv.mp4"
                    intro_dur = probe(intro_file[0])
                    run_ffmpeg_with_logging([FF, "-y", "-i", str(intro_file[0]), "-vf", fit_full, "-r", "25"] + enc_fast + [str(intro_conv)], job, get_msg(ui_lang, "conv_intro"), 52, 58, total_duration=intro_dur)
                    cl.write("file 'intro_conv.mp4'\n")
                cl.write(f"file '{predigt_temp.name}'\n")
                if has_outro:
                    outro_conv = d / "outro_conv.mp4"
                    outro_dur = probe(outro_file[0])
                    run_ffmpeg_with_logging([FF, "-y", "-i", str(outro_file[0]), "-vf", fit_full, "-r", "25"] + enc_fast + [str(outro_conv)], job, get_msg(ui_lang, "conv_outro"), 58, 66, total_duration=outro_dur)
                    cl.write("file 'outro_conv.mp4'\n")
            run_ffmpeg_with_logging([FF, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(out_main)], job, get_msg(ui_lang, "concat"), 66, 74, total_duration=total_dur)
        else:
            if predigt_temp != out_main:
                shutil.copy(str(predigt_temp), str(out_main))

        job["pct"] = 75

        clip_start = slides[0][1] if slides else 60.0
        clip_dur = 60.0
        if clip_start + clip_dur > total_dur:
            clip_start = max(0.0, total_dur - clip_dur)

        cmd_short = [
            FF, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src),
            "-vf", "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920,setsar=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac",
            str(out_short)
        ]
        run_ffmpeg_with_logging(cmd_short, job, get_msg(ui_lang, "rendering_short"), 76, 92, total_duration=clip_dur)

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


def get_youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if YT_TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(YT_TOKEN_FILE), YT_SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not YT_CLIENT_SECRET.exists():
                raise FileNotFoundError("client_secret.json fehlt im Projektordner.")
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
        thumb_path = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        thumb_set = False

        if p.get("set_thumbnail", True) and thumb_path.exists() and video_id:
            job["msg"] = get_msg(ui_lang, "yt_thumb")
            job["pct"] = 90
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")
                ).execute()
                thumb_set = True
            except Exception as te:
                print(f"[WARN] Thumbnail upload failed: {te}")

        job.update(
            state="done",
            pct=100,
            msg=get_msg(ui_lang, "yt_done"),
            youtube_url=f"https://youtu.be/{video_id}" if video_id else None,
            thumbnail_set=thumb_set,
        )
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
        if path.startswith("/status/"):
            return self.send(json.dumps(JOBS.get(path[8:], {"state": "error", "msg": "Unknown"})).encode())
        if path.startswith("/video/"):
            sid_part = path[7:]
            d = WORK / sid_part
            if d.exists():
                v_files = list(d.glob("video.*"))
                if v_files:
                    vf = v_files[0]
                    file_size = vf.stat().st_size
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(file_size))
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

            payload = json.dumps({"ok": True, "saved_as": rel_display}, ensure_ascii=False).encode("utf-8")
            return self.send(payload)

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
            created = generate_missing_files(p.get("ids"))
            return self.send(json.dumps({"ok": True, "created": created}, ensure_ascii=False).encode("utf-8"))

        p["sid"] = re.sub(r"[^\w\-]", "_", p.get("sid", "default"))
        ui_lang = p.get("ui_lang", "de")

        if path == "/youtube-upload":
            jid = p.get("jid") or (p["sid"] + "_yt")
            p["jid"] = jid
            JOBS[jid] = {"state": "run", "pct": 5, "msg": get_msg(ui_lang, "yt_connecting"), "files": [], "refs": []}
            threading.Thread(target=upload_to_youtube_job, args=(p,), daemon=True).start()
            return self.send(b'{"ok":true}')

        auto = path == "/analyze"
        jid = p.get("jid") or (p["sid"] + ("a" if auto else ""))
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
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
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
