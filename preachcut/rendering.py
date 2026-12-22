"""FFmpeg discovery, video probing, overlays, custom thumbnails, and 9:16 YuNet face-tracked short rendering."""

import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import media_ai

from .config import BASE, CONFIG_DIR, MODELS_DIR, OUT, get_brand, get_msg, get_settings

FF = "ffmpeg"


def resolve_ffmpeg():
    global FF
    try:
        import imageio_ffmpeg
        ff_path = imageio_ffmpeg.get_ffmpeg_exe()
        if ff_path and Path(ff_path).exists():
            FF = ff_path
            return FF
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    FF = found or "ffmpeg"
    return FF


def get_ffmpeg():
    global FF
    if FF == "ffmpeg":
        resolve_ffmpeg()
    return FF


# --- Render-Qualität & Audio-Mastering (Paket 1) ---
# "high" ist der Standard: YouTube komprimiert danach noch einmal, deshalb
# lohnt sich ein sauberer Ausgangs-Encode (CRF 19, preset medium, 192k Audio).
# "fast" entspricht dem früheren Verhalten (ultrafast/CRF 23/128k) für
# schwache Rechner oder schnelle Vorschauen.
QUALITY_PROFILES = {
    "fast": {"preset": "ultrafast", "crf": "23", "audio_bitrate": "128k"},
    "high": {"preset": "medium", "crf": "19", "audio_bitrate": "192k"},
    # Vorschau: gleiche Inhalte/Einblendungen, aber kleine Auflösung und
    # schnellster Encode – für die Review, nicht für den Upload.
    "preview": {"preset": "ultrafast", "crf": "28", "audio_bitrate": "96k"},
}
PREVIEW_LONG_SIZE = (854, 480)
PREVIEW_SHORT_SIZE = (540, 960)
FINAL_LONG_SIZE = (1920, 1080)
FINAL_SHORT_SIZE = (1080, 1920)

# YouTube normalisiert auf ca. -14 LUFS; wir liefern direkt in diesem Bereich,
# damit die Predigt nicht leiser wirkt als andere Videos.
LOUDNORM_TARGET = "I=-14:TP=-1.0:LRA=11"
# Hochpass gegen Brummen/Rumpeln + sanfte Kompression gegen Lautstärke-
# Sprünge zwischen leisen und lauten Stellen. Bewusst dezent eingestellt.
AUDIO_PRE_CHAIN = "highpass=f=70,acompressor=threshold=0.125:ratio=3:attack=20:release=250"


def get_quality_profile(preview=False):
    if preview:
        return QUALITY_PROFILES["preview"]
    name = str(get_settings().get("render_quality") or "high").lower()
    return QUALITY_PROFILES.get(name, QUALITY_PROFILES["high"])


_HARDWARE_ENCODER_CACHE = None
import threading as _threading
# Max. 2 gleichzeitige Hardware-Encodes: 4 parallele AMF-Sessions
# (Langversion + 3 Shorts) stürzen auf Windows mit 0xC0000005 ab.
_HW_ENCODE_SEMAPHORE = _threading.Semaphore(2)


def detect_hardware_encoder():
    """Hardware-H.264-Encoder finden (NVENC/QSV/VideoToolbox/AMF).

    Entscheidend ist ein echter Mini-Test-Encode: Viele FFmpeg-Builds listen
    Encoder, die ohne passende Grafikkarte/Treiber sofort fehlschlagen.
    Ergebnis wird gecacht; None bedeutet ehrlich CPU.
    """
    global _HARDWARE_ENCODER_CACHE
    if _HARDWARE_ENCODER_CACHE is not None:
        return _HARDWARE_ENCODER_CACHE or None
    found = ""
    for encoder in ("h264_nvenc", "h264_amf", "h264_qsv", "h264_videotoolbox"):
        try:
            r = subprocess.run(
                [get_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=size=320x240:rate=10:duration=0.5",
                 "-c:v", encoder, "-f", "null", "-"],
                capture_output=True, text=True, timeout=25)
            if r.returncode == 0:
                found = encoder
                break
        except Exception:
            continue
    _HARDWARE_ENCODER_CACHE = found
    if found:
        print(f"[Render] Hardware-Encoder aktiv: {found} (schneller, CPU bleibt frei)", flush=True)
    else:
        print("[Render] Kein Hardware-Encoder gefunden – CPU (libx264) wird genutzt.", flush=True)
    return found or None


def video_encode_args(profile=None):
    profile = profile or get_quality_profile()
    choice = str(get_settings().get("render_encoder") or "auto").lower()
    encoder = detect_hardware_encoder() if choice in ("auto", "gpu") else None
    color = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    if encoder == "h264_nvenc":
        # CQ entspricht ungefähr CRF; p5 = gute Qualität bei hohem Tempo
        return ["-c:v", encoder, "-preset", "p5", "-cq", profile["crf"],
                "-profile:v", "high"] + color
    if encoder == "h264_qsv":
        return ["-c:v", encoder, "-preset", "medium", "-global_quality", profile["crf"],
                "-profile:v", "high"] + color
    if encoder == "h264_videotoolbox":
        quality = max(35, 100 - int(profile["crf"]) * 2)
        return ["-c:v", encoder, "-q:v", str(quality), "-profile:v", "high"] + color
    if encoder == "h264_amf":
        # AMD (Windows): Transcoding-Modus + konstante Qualität (CQP),
        # Pre-Analysis/VBAQ für bessere Qualität bei gleicher Dateigröße.
        return ["-c:v", encoder, "-usage", "transcoding", "-quality", "speed" if profile and str(profile.get("crf")) == "28" else "balanced",
                "-rc", "cqp", "-qp_i", profile["crf"], "-qp_p", profile["crf"],
                "-qp_b", str(int(profile["crf"]) + 2),
                "-preanalysis", "false" if str(profile.get("crf")) == "28" else "true",
                "-vbaq", "false" if str(profile.get("crf")) == "28" else "true",
                "-profile:v", "high"] + color
    return [
        "-c:v", "libx264", "-preset", profile["preset"], "-crf", profile["crf"],
        "-profile:v", "high",
    ] + color


def audio_encode_args(profile=None):
    profile = profile or get_quality_profile()
    return ["-c:a", "aac", "-b:a", profile["audio_bitrate"], "-ar", "48000", "-ac", "2"]


def _probe_stderr(src):
    try:
        return subprocess.run([get_ffmpeg(), "-hide_banner", "-i", str(src)],
                              capture_output=True, text=True, timeout=30).stderr or ""
    except Exception:
        return ""


def has_audio_stream(src):
    return "Audio:" in _probe_stderr(src)


def probe_video_size(src):
    m = re.search(r"Video:.*? (\d{2,5})x(\d{2,5})", _probe_stderr(src))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _audio_fades(duration, fade_in, fade_out):
    parts = []
    if duration and duration > 1.0:
        if fade_in > 0:
            parts.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        if fade_out > 0 and duration > fade_out + 0.2:
            parts.append(f"afade=t=out:st={max(0.0, duration - fade_out):.2f}:d={fade_out:.2f}")
    return parts


def _measure_loudness(src, start_sec, duration, job=None):
    """Erster Loudnorm-Durchlauf: misst die Lautheit des Ausschnitts.

    Gibt das gemessene Dict zurück oder None, wenn Messung nicht möglich
    ist (kein Ton, Stille, FFmpeg-Fehler) – dann wird ohne Loudnorm
    gerendert statt abzubrechen.
    """
    if job is not None and job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    cmd = [get_ffmpeg(), "-hide_banner", "-nostats",
           "-ss", f"{start_sec:.3f}", "-t", f"{duration:.3f}", "-i", str(src),
           "-vn", "-af", f"{AUDIO_PRE_CHAIN},loudnorm={LOUDNORM_TARGET}:print_format=json",
           "-f", "null", "-"]
    try:
        process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        while True:
            try:
                _, stderr = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if job is not None and job.get("state") == "cancelled":
                    process.terminate()
                    raise InterruptedError("Cancelled")
    except InterruptedError:
        raise
    except Exception:
        return None
    if process.returncode != 0:
        return None
    # Das JSON steht am Ende der FFmpeg-Ausgabe.
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        measured = json.loads(stderr[start:end + 1])
        values = {k: float(measured[k]) for k in
                  ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except Exception:
        return None
    if not all(math.isfinite(v) for v in values.values()):
        return None
    # Praktisch stille Spur: Loudnorm würde nur Rauschen hochziehen.
    if values["input_i"] <= -60.0:
        return None
    return values


def build_audio_filter(src, start_sec, duration, job=None, fade_in=0.4, fade_out=0.6):
    """Audio-Filterkette fürs Rendering oder None, wenn die Quelle stumm ist.

    Mit Mastering: Hochpass + Kompression + Zwei-Pass-Loudnorm auf
    -14 LUFS (linear, wenn möglich) + Fades. Ohne Mastering bleiben nur
    die Fades, damit Anfang/Ende nicht hart einsetzen.
    """
    if not has_audio_stream(src):
        return None
    fades = _audio_fades(duration, fade_in, fade_out)
    if not get_settings().get("audio_mastering_enabled", True):
        return ",".join(fades) if fades else "anull"
    if job is not None:
        job["msg"] = "Audio wird vermessen (Lautheit) …"
    # Messung cachen: Vorschau und Final-Render messen dieselbe Stelle
    # nicht zweimal (bei 40 Min. Predigt ein spürbarer Block).
    cache_key = None
    measured = None
    try:
        import hashlib
        stat = Path(src).stat()
        cache_key = hashlib.sha256(
            f"{stat.st_size}-{stat.st_mtime_ns}-{start_sec:.1f}-{duration:.1f}".encode()).hexdigest()[:24]
        cache_file = CONFIG_DIR / f"loudness_{cache_key}.json"
        if cache_file.exists():
            measured = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        cache_file = None
    if measured is None:
        measured = _measure_loudness(src, start_sec, duration, job=job)
        try:
            if measured is not None and cache_file:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(measured), encoding="utf-8")
        except Exception:
            pass
    if measured is None:
        # Messung fehlgeschlagen/still: nur Vor-Kette + Fades, kein Abbruch.
        return ",".join([AUDIO_PRE_CHAIN, "aresample=48000"] + fades)
    loudnorm = (
        f"loudnorm={LOUDNORM_TARGET}"
        f":measured_I={measured['input_i']:.2f}"
        f":measured_TP={measured['input_tp']:.2f}"
        f":measured_LRA={measured['input_lra']:.2f}"
        f":measured_thresh={measured['input_thresh']:.2f}"
        f":offset={measured['target_offset']:.2f}"
        ":linear=true"
    )
    return ",".join([AUDIO_PRE_CHAIN, loudnorm, "aresample=48000"] + fades)


def video_fade_filter(duration, fade_in=0.4, fade_out=0.6):
    if not duration or duration <= 2.0:
        return ""
    parts = [f"fade=t=in:st=0:d={fade_in:.2f}"]
    if duration > fade_out + fade_in:
        parts.append(f"fade=t=out:st={max(0.0, duration - fade_out):.2f}:d={fade_out:.2f}")
    return "," + ",".join(parts)


def probe(f):
    t = subprocess.run([get_ffmpeg(), "-i", str(f)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    return (int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 5)


def _software_fallback_cmd(cmd):
    """Hardware-Encoder-Argumente durch libx264 ersetzen (Crash-Retry)."""
    cmd = list(cmd)
    if "-c:v" not in cmd:
        return cmd
    i = cmd.index("-c:v")
    # Encoder-spezifische Optionen bis zum nächsten allgemeinen Schalter entfernen
    drop_with_value = {"-preset", "-cq", "-global_quality", "-q:v", "-usage",
                       "-quality", "-rc", "-qp_i", "-qp_p", "-qp_b",
                       "-preanalysis", "-vbaq"}
    out = cmd[:i] + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]
    j = i + 2
    while j < len(cmd):
        if cmd[j] in drop_with_value:
            j += 2
            continue
        out.append(cmd[j])
        j += 1
    return out


def run_ffmpeg_with_logging(cmd, job, desc, start_pct, end_pct, total_duration=None):
    if job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    job["msg"], job["pct"] = desc, start_pct
    import time as _time
    from .debuglog import log as _dlog
    _enc = cmd[cmd.index("-c:v") + 1] if "-c:v" in cmd else ""
    is_hardware = _enc.startswith("h264_") and _enc != "h264"
    if is_hardware:
        _HW_ENCODE_SEMAPHORE.acquire()
    try:
        _t0 = _time.time()
        _dlog(f"FFmpeg START {desc} | Encoder {_enc or '-'} | Ziel {Path(str(cmd[-1])).name}")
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
        _dlog(f"FFmpeg ENDE  {desc} | {_time.time() - _t0:.1f}s | Code {ret}")
    finally:
        if is_hardware:
            _HW_ENCODE_SEMAPHORE.release()
    if ret != 0 and is_hardware:
        # 3221225477 = 0xC0000005 (Access Violation im GPU-Treiber).
        # Statt den ganzen Lauf abzubrechen: einmal per CPU wiederholen.
        print(f"[Render] Hardware-Encoder abgestürzt (Code {ret}) bei {desc} – Wiederholung per CPU (libx264).", flush=True)
        _dlog(f"FFmpeg RETRY {desc} | CPU-Fallback nach Code {ret}")
        return run_ffmpeg_with_logging(_software_fallback_cmd(cmd), job, desc,
                                       start_pct, end_pct, total_duration=total_duration)
    if ret != 0:
        raise RuntimeError(f"{desc} failed with exit code {ret}")
    job["pct"] = end_pct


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


def load_pillow_font(size, bold=False):
    from PIL import ImageFont
    brand = get_brand()
    custom_font = brand.get("typography", {}).get("custom_font_file", "")
    candidates = []
    if custom_font and (BASE / custom_font).exists():
        candidates.append(str(BASE / custom_font))
    if bold:
        candidates.extend(["arialbd.ttf", "DejaVuSans-Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"])
    else:
        candidates.extend(["arial.ttf", "DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"])
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def render_brand_short_overlay_image(part_label, verse_text, out_path):
    from PIL import Image, ImageDraw, ImageOps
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
    ref_font = load_pillow_font(46, bold=True)
    verse_font = load_pillow_font(52, bold=False)
    sub_font = load_pillow_font(28, bold=True)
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


def _dedupe_label(label):
    """„Lukas 24a Lukas 24a“ / „Tag: MerksTag: Merksatz“ auf einmal kürzen."""
    text = " ".join(str(label or "").split())
    if not text:
        return ""
    words = text.split()
    half = len(words) // 2
    if half and words[:half] == words[half:half * 2]:
        return " ".join(words[:half])
    # Verschmolzene Wiederholung, z. B. „Tag: MerksTag: Merksatz“
    if ":" in text:
        head, _, tail = text.partition(":")
        tail = tail.strip()
        if tail and head.strip().lower() in tail.lower() and len(tail) > len(head):
            # „Tag: Merksatz“ aus dem zweiten Teil rekonstruieren
            return f"{head.strip()}: {tail.split(':')[-1].strip()}" if ":" in tail else text
    return text


def render_short_verse_card(part_label, verse_text, out_path):
    """Vers als kleines, halbtransparentes Fenster (PNG mit Alpha).

    Liegt oben über dem Sprecher statt den ganzen Short zu verdecken.
    """
    from PIL import Image, ImageDraw
    brand = get_brand()
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    img = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Karte oben, Sprecher bleibt darunter sichtbar
    draw.rounded_rectangle((56, 150, 1024, 640), radius=36,
                           fill=(13, 20, 38, 215), outline=primary_rgb + (255,), width=4)
    title = _dedupe_label(part_label)
    if title:
        draw.text((110, 195), title, fill=accent_rgb + (255,),
                  font=load_pillow_font(48, bold=True))
        draw.line((110, 272, 970, 272), fill=primary_rgb + (255,), width=3)
    y = 305 if title else 205
    for line in wrap_text_lines(draw, verse_text or "", load_pillow_font(46), 860, max_lines=5):
        draw.text((110, y), line, fill=(248, 250, 252, 255), font=load_pillow_font(46))
        y += 62
    if brand.get("church_name"):
        draw.text((110, 575), brand["church_name"].strip(), fill=accent_rgb + (255,),
                  font=load_pillow_font(28, bold=True))
    img.save(str(out_path), format="PNG")


def cutout_speaker(speaker_img):
    """Sprecher per GrabCut freistellen (OpenCV, lokal, kein Modell-Download).

    Der Ausschnitt ist bereits eng um Kopf/Schultern; GrabCut trennt Person
    vom Hintergrund. Kanten werden leicht weichgezeichnet. Bei Problemen
    kommt None zurück und das Rechteck-Bild wird verwendet.
    """
    try:
        import cv2
        import numpy as np
        from PIL import Image, ImageFilter
        img = speaker_img.convert("RGB")
        # GrabCut auf begrenzter Größe = schnell genug
        work = img.copy()
        work.thumbnail((640, 640))
        arr = cv2.cvtColor(np.array(work), cv2.COLOR_RGB2BGR)
        h, w = arr.shape[:2]
        mask = np.zeros((h, w), np.uint8)
        bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
        rect = (max(1, int(w * 0.08)), max(1, int(h * 0.03)),
                max(2, int(w * 0.84)), max(2, int(h * 0.97)))
        cv2.grabCut(arr, mask, rect, bgd, fgd, 4, cv2.GC_INIT_WITH_RECT)
        alpha = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype("uint8")
        if alpha.mean() < 12 or alpha.mean() > 245:
            return None  # unplausibel: fast alles weg oder fast nichts
        rows = np.where(alpha > 0)[0]
        if len(rows) and rows.mean() / max(1, h) > 0.68:
            return None  # nur untere Bildhälfte (Beine) – kein Sprecher-Cutout
        alpha_img = Image.fromarray(alpha).resize(img.size, Image.Resampling.LANCZOS)
        alpha_img = alpha_img.filter(ImageFilter.GaussianBlur(1.2))
        out = img.convert("RGBA")
        out.putalpha(alpha_img)
        # Sticker-Rand: weißer Saum verdeckt fransige Freistell-Kanten
        # und lässt die Person wie einen Aufkleber wirken.
        border_w = max(4, int(min(img.size) * 0.012))
        grown = alpha_img.filter(ImageFilter.MaxFilter(border_w * 2 + 1))
        grown = grown.filter(ImageFilter.GaussianBlur(1.0))
        sticker = Image.new("RGBA", img.size, (255, 255, 255, 0))
        sticker.putalpha(grown)
        sticker.alpha_composite(out)
        return sticker
    except Exception:
        return None


def build_custom_thumbnail(best_scene, out_custom, thumb_title, tpl_path=None):
    from PIL import Image, ImageDraw, ImageOps
    brand = get_brand()
    # Eigene Vorlage mit Sprecher-Platzhalter: Vorlage ist das Design,
    # der Sprecher-Ausschnitt kommt genau in das gezogene Rechteck.
    placeholder = brand.get("thumbnail_placeholder") or {}
    if (tpl_path and tpl_path.exists()
            and tpl_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            and all(k in placeholder for k in ("x", "y", "w", "h"))):
        canvas = ImageOps.fit(Image.open(str(tpl_path)).convert("RGB"), (1280, 720),
                              method=Image.Resampling.LANCZOS)
        px = int(max(0.0, min(0.95, float(placeholder["x"]))) * 1280)
        py = int(max(0.0, min(0.95, float(placeholder["y"]))) * 720)
        pw = int(max(0.05, min(1.0, float(placeholder["w"]))) * 1280)
        ph = int(max(0.05, min(1.0, float(placeholder["h"]))) * 720)
        pw, ph = min(pw, 1280 - px), min(ph, 720 - py)
        if best_scene and best_scene.exists() and pw > 40 and ph > 40:
            # Größe orientiert sich am Platzhalter; der Regler zoomt die
            # Person darin (größer = näher, kleiner = mehr Luft).
            scale = max(0.6, min(1.8, float(placeholder.get("scale", 1.0))))
            sw, sh = max(40, int(pw * scale)), max(40, int(ph * scale))
            speaker = ImageOps.fit(Image.open(str(best_scene)).convert("RGB"), (sw, sh),
                                   method=Image.Resampling.LANCZOS)
            cut = cutout_speaker(speaker) if placeholder.get("cutout", True) else None
            # Unterkante bündig mit Platzhalter, horizontal zentriert
            paste_x = px + (pw - sw) // 2
            paste_y = py + ph - sh
            if cut is not None:
                canvas.paste(cut, (paste_x, paste_y), cut)
            else:
                mask = Image.new("L", (sw, sh), 0)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, sw, sh), radius=18, fill=255)
                canvas.paste(speaker, (paste_x, paste_y), mask)
        canvas.save(str(out_custom), format="JPEG", quality=95)
        return
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    secondary_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    canvas = Image.new("RGB", (1280, 720), bg_rgb)
    draw = ImageDraw.Draw(canvas)
    speaker_box = (48, 64, 620, 656)
    draw.rounded_rectangle(speaker_box, radius=24, fill=(30, 41, 59), outline=primary_rgb, width=3)
    if best_scene and best_scene.exists():
        sp_img = ImageOps.fit(Image.open(str(best_scene)).convert("RGB"), (560, 580), method=Image.Resampling.LANCZOS)
        cut = cutout_speaker(sp_img)
        if cut is not None:
            canvas.paste(cut, (54, 70), cut)
        else:
            canvas.paste(sp_img, (54, 70))
    template_note = ""
    if tpl_path and tpl_path.exists():
        if tpl_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
            tpl_img = ImageOps.fit(Image.open(str(tpl_path)).convert("RGB"), (568, 580), method=Image.Resampling.LANCZOS)
            canvas.paste(tpl_img, (658, 70))
        else:
            template_note = extract_template_text(tpl_path)
    if not template_note:
        panel_box = (652, 64, 1232, 656)
        draw.rounded_rectangle(panel_box, radius=24, fill=(23, 32, 50), outline=secondary_rgb, width=2)
    title_font = load_pillow_font(48, bold=True)
    body_font = load_pillow_font(24, bold=False)
    badge_font = load_pillow_font(18, bold=True)
    logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
    if logo_path:
        logo_img = Image.open(str(logo_path)).convert("RGBA")
        logo_img.thumbnail((140, 56))
        canvas.paste(logo_img, (1070, 86), logo_img if logo_img.mode == "RGBA" else None)
    church_badge = (brand.get("church_name") or "PREACHCUT").upper()[:24]
    draw.rounded_rectangle((684, 96, 920, 132), radius=8, fill=primary_rgb)
    draw.text((700, 103), church_badge, fill=fg_rgb, font=badge_font)
    y = 160
    for line in wrap_text_lines(draw, (thumb_title or "Predigt").strip(), title_font, 516):
        draw.text((684, y), line, fill=fg_rgb, font=title_font)
        y += 60
    if template_note:
        y += 18
        for line in wrap_text_lines(draw, template_note, body_font, 516):
            draw.text((684, y), line, fill=(203, 213, 225), font=body_font)
            y += 34
    canvas.save(str(out_custom), format="JPEG", quality=95)
    if best_scene and not best_scene.exists():
        shutil.copy(str(out_custom), str(best_scene))

# --- Untertitel, Hook & Bibelstellen-Lower-Thirds (Paket 2) ---

def load_word_timestamps(session_dir):
    """Wort-Zeitstempel aus der Analyse laden (words.json) oder []."""
    try:
        words = json.loads((Path(session_dir) / "words.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    cleaned = []
    for w in words or []:
        text = str(w.get("word") or "").strip()
        if not text:
            continue
        try:
            start, end = float(w["start"]), float(w.get("end", w["start"]))
        except Exception:
            continue
        cleaned.append({"start": start, "end": max(end, start + 0.05), "word": text})
    return sorted(cleaned, key=lambda w: w["start"])


def group_caption_words(words, max_words=4, max_chars=24, max_gap=0.8):
    """Wörter in kurze, gut lesbare Untertitel-Gruppen packen."""
    groups, current = [], []
    for w in words:
        if current:
            gap = w["start"] - current[-1]["end"]
            chars = sum(len(x["word"]) + 1 for x in current) + len(w["word"])
            sentence_end = current[-1]["word"].endswith((".", "!", "?", "…"))
            if gap > max_gap or len(current) >= max_words or chars > max_chars or sentence_end:
                groups.append(current)
                current = []
        current.append(w)
    if current:
        groups.append(current)
    return groups


def _ass_time(seconds):
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_escape(text):
    return str(text or "").replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_short_captions_ass(session_dir, clip_start, clip_dur, hook_title=""):
    """ASS-Datei mit Wort-für-Wort-Untertiteln für den 9:16-Short bauen.

    Die meisten schauen Shorts stumm: große, gut lesbare Captions in der
    Safe Zone (oberhalb der App-Buttons), aktuelles Wort wird per Karaoke
    von Grau auf Weiß gefüllt. Dazu ein Hook-Titel in den ersten Sekunden.
    Gibt den Dateipfad zurück oder None, wenn keine Wörter im Ausschnitt.
    """
    if not get_settings().get("short_captions_enabled", True):
        return None
    words = [
        {"start": w["start"] - clip_start, "end": w["end"] - clip_start, "word": w["word"]}
        for w in load_word_timestamps(session_dir)
        if w["end"] > clip_start and w["start"] < clip_start + clip_dur
    ]
    words = [{"start": max(0.0, w["start"]), "end": min(clip_dur, w["end"]), "word": w["word"]}
             for w in words]
    if not words:
        return None
    brand = get_brand()
    accent = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    # ASS-Farben sind &HAABBGGRR.
    accent_ass = f"&H00{accent[2]:02X}{accent[1]:02X}{accent[0]:02X}"
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # Caption: unten, aber oberhalb der Shorts-UI (MarginV 430)
        f"Style: Caption,Arial,68,&H00FFFFFF,&H009E9E9E,&H00000000,&H96000000,"
        f"-1,0,0,0,100,100,0,0,1,6,2,2,70,70,430,1\n"
        # Hook: oben in der Safe Zone
        f"Style: Hook,Arial,58,{accent_ass},&H00FFFFFF,&H00000000,&H96000000,"
        f"-1,0,0,0,100,100,0,0,1,5,2,8,80,80,190,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    hook = " ".join(str(hook_title or "").split())[:64]
    if hook:
        events.append(
            f"Dialogue: 1,{_ass_time(0)},{_ass_time(min(2.4, clip_dur))},Hook,,0,0,0,,"
            f"{{\\fad(150,250)}}{_ass_escape(hook)}")
    groups = group_caption_words(words)
    for idx, group in enumerate(groups):
        start = group[0]["start"]
        end = group[-1]["end"] + 0.18
        if idx + 1 < len(groups):
            end = min(end, groups[idx + 1][0]["start"])
        end = min(end, clip_dur)
        if end <= start:
            continue
        parts = []
        for wi, w in enumerate(group):
            next_start = group[wi + 1]["start"] if wi + 1 < len(group) else w["end"]
            karaoke_cs = max(8, int(round((next_start - w["start"]) * 100)))
            parts.append(f"{{\\k{karaoke_cs}}}{_ass_escape(w['word'])}")
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Caption,,0,0,0,,"
            + " ".join(parts))
    if not events:
        return None
    ass_path = Path(session_dir) / f"short_captions_{int(clip_start * 10)}.ass"
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return ass_path


def _subtitles_filter(ass_path):
    """subtitles-Filter mit sicher maskiertem Pfad (auch Windows C:\\...)."""
    path = str(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return f"subtitles=filename='{path}'"


def _srt_time(seconds):
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        s, ms = s + 1, 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt_subtitles(session_dir, out_path, trim_start, active_dur, time_offset=0.0):
    """SRT-Untertitel für die Langversion (YouTube-Upload) schreiben.

    Zeitstempel sind relativ zum Schnittanfang. Gibt den Pfad zurück
    oder None, wenn kein Transkript vorhanden ist.
    """
    words = [
        {"start": max(0.0, w["start"] - trim_start) + time_offset,
         "end": min(active_dur, w["end"] - trim_start) + time_offset, "word": w["word"]}
        for w in load_word_timestamps(session_dir)
        if w["end"] > trim_start and w["start"] < trim_start + active_dur
    ]
    if not words:
        return None
    lines = []
    groups = group_caption_words(words, max_words=9, max_chars=46, max_gap=1.0)
    for idx, group in enumerate(groups, start=1):
        start, end = group[0]["start"], max(group[-1]["end"], group[0]["start"] + 0.6)
        lines.append(f"{idx}\n{_srt_time(start)} --> {_srt_time(end)}\n"
                     f"{' '.join(w['word'] for w in group)}\n")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def render_verse_lower_third(ref, text, out_path):
    """Bibelstellen-Einblendung als PNG mit transparentem Hintergrund."""
    from PIL import Image, ImageDraw
    brand = get_brand()
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ref_font = load_pillow_font(44, bold=True)
    text_font = load_pillow_font(34, bold=False)
    lines = wrap_text_lines(draw, " ".join(str(text or "").split()), text_font, 1180, max_lines=2)
    box_h = 92 + (len(lines) * 46 if lines else 0)
    x0, y1 = 90, 990
    y0 = y1 - box_h
    draw.rounded_rectangle((x0, y0, x0 + 1280, y1), radius=22, fill=(10, 15, 30, 205))
    draw.rounded_rectangle((x0, y0, x0 + 14, y1), radius=7, fill=accent_rgb + (255,))
    draw.text((x0 + 44, y0 + 22), str(ref or "").strip(), fill=accent_rgb + (255,), font=ref_font)
    y = y0 + 84
    for line in lines:
        draw.text((x0 + 44, y), line, fill=(248, 250, 252, 255), font=text_font)
        y += 46
    img.save(str(out_path), format="PNG")
    return out_path


def speaker_lower_third_overlay(session_dir, active_dur):
    """Sprechername + Gemeinde als ruhige Einblendung in den ersten Sekunden."""
    settings = get_settings()
    name = str(settings.get("speaker_name") or "").strip()
    if not name or not settings.get("speaker_lower_third_enabled", True) or active_dur < 14:
        return None
    from PIL import Image, ImageDraw
    brand = get_brand()
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    church = str(brand.get("church_name") or "").strip()
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    name_font = load_pillow_font(52, bold=True)
    sub_font = load_pillow_font(34, bold=False)
    box_h = 150 if church else 104
    x0, y1 = 90, 990
    draw.rounded_rectangle((x0, y1 - box_h, x0 + 980, y1), radius=22, fill=(10, 15, 30, 205))
    draw.rounded_rectangle((x0, y1 - box_h, x0 + 14, y1), radius=7, fill=accent_rgb + (255,))
    draw.text((x0 + 44, y1 - box_h + 24), name[:42], fill=(248, 250, 252, 255), font=name_font)
    if church:
        draw.text((x0 + 44, y1 - box_h + 92), church[:52], fill=accent_rgb + (255,), font=sub_font)
    png = Path(session_dir) / "lower_third_speaker.png"
    img.save(str(png), format="PNG")
    return (png, 4.0, 10.0)


def logo_corner_overlay(session_dir, active_dur):
    """Dezentes Gemeinde-Logo oben rechts, halbtransparent."""
    if not get_settings().get("logo_corner_enabled", False):
        return None
    brand = get_brand()
    logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
    if not logo_path:
        return None
    from PIL import Image
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    logo = Image.open(str(logo_path)).convert("RGBA")
    logo.thumbnail((220, 110))
    alpha = logo.getchannel("A").point(lambda a: int(a * 0.75))
    logo.putalpha(alpha)
    img.paste(logo, (1920 - logo.width - 48, 40), logo)
    png = Path(session_dir) / "logo_corner.png"
    img.save(str(png), format="PNG")
    return (png, 0.5, max(1.0, active_dur - 0.5))


def render_verse_panel_over_pip(ref, text, rect, out_path):
    """Eigenes lesbares Vers-Panel exakt über der kleinen Original-Folie
    (Bild-in-Bild rechts unten) – ersetzt die schlecht lesbare Kopie."""
    from PIL import Image, ImageDraw
    brand = get_brand()
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x0, y0 = int(rect[0] * 1920), int(rect[1] * 1080)
    x1, y1 = int(rect[2] * 1920), int(rect[3] * 1080)
    draw.rectangle((x0, y0, x1, y1), fill=bg_rgb + (255,))
    draw.rectangle((x0, y0, x0 + 10, y1), fill=accent_rgb + (255,))
    pad = 36
    ref_font = load_pillow_font(40, bold=True)
    text_font = load_pillow_font(33, bold=False)
    draw.text((x0 + pad, y0 + 26), str(ref or "").strip(), fill=accent_rgb, font=ref_font)
    lines = wrap_text_lines(draw, " ".join(str(text or "").split()), text_font,
                            (x1 - x0) - pad * 2, max_lines=7)
    y = y0 + 92
    for line in lines:
        if y > y1 - 52:
            break
        draw.text((x0 + pad, y), line, fill=fg_rgb, font=text_font)
        y += 44
    img.save(str(out_path), format="PNG")
    return out_path


def verse_lower_third_overlays(segments, session_dir, trim_start, active_dur, src=None):
    """Lower-Third-Overlays für erkannte Bibelstellen vorbereiten.

    Gibt eine Liste (png_path, start_rel, end_rel) zurück. Stellen, deren
    Folie schon im Video zu sehen ist, werden übersprungen (doppelt wäre
    unruhig), ebenso reine Tag-Treffer und zu dichte Wiederholungen.
    """
    if not get_settings().get("verse_lower_thirds_enabled", True):
        return []
    overlays, last_end = [], -10.0
    for seg in segments or []:
        ref = str(seg.get("ref") or "").strip()
        if not ref or ref.lower().startswith("tag:"):
            continue
        pip_rect = None
        if seg.get("slide_present_in_video"):
            # Bildfüllende Folie: nichts darüber (gut lesbar).
            # Kleine Folie (Bild-in-Bild): eigenes Panel exakt darüber.
            if src is None:
                continue
            rect = media_ai.detect_slide_rect(src, get_ffmpeg(),
                                              float(seg.get("t") or 0.0), 8.0)
            if not rect or (rect[2] - rect[0] > 0.75 and rect[3] - rect[1] > 0.75):
                continue
            pip_rect = rect
        start = float(seg.get("t") or 0.0) - trim_start
        if start < 1.0 or start > active_dur - 3.0 or start < last_end + 4.0:
            continue
        text = str(seg.get("text") or "")
        duration = min(14.0, max(8.0, 3.5 + len(text) / 20.0)) if pip_rect \
            else min(9.0, max(5.0, 3.5 + len(text) / 28.0))
        end = min(active_dur - 0.7, start + duration)
        png = Path(session_dir) / f"lower_third_{len(overlays) + 1}.png"
        try:
            if pip_rect:
                render_verse_panel_over_pip(ref, text, pip_rect, png)
                print(f"[Langversion] Kleine Folie bei {pip_rect[0]:.2f},{pip_rect[1]:.2f}: "
                      "eigenes Vers-Panel darüber.", flush=True)
            else:
                render_verse_lower_third(ref, text, png)
        except Exception:
            continue
        overlays.append((png, round(start, 2), round(end, 2)))
        last_end = end
        if len(overlays) >= 12:
            break
    return overlays

def _short_thumb_title(title, max_words=4):
    words = " ".join(str(title or "Predigt").split()).replace("|", " ").split()
    # Füllwörter am Ende vermeiden, Kernbotschaft zuerst
    return " ".join(words[:max_words]) or "Predigt"


def build_thumbnail_variants(best_scene, out_dir, thumb_title, ref="", tpl_path=None):
    """Drei Thumbnail-Varianten zur Auswahl in der Review.

    A: bisheriges Layout (Sprecher + Titelpanel).
    B: Sprecher groß rechts, nur 3–4 große Wörter links – auf dem Handy
       am besten lesbar.
    C: Ruhig/minimal mit großer Bibelstelle bzw. Kurztitel.
    """
    from PIL import Image, ImageDraw, ImageEnhance, ImageOps
    brand = get_brand()
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    church = (brand.get("church_name") or "").strip()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    variants = []

    speaker_scene = Path(best_scene) if best_scene and Path(best_scene).exists() else None

    # --- Variante B: groß und wenige Wörter ---
    canvas = Image.new("RGB", (1280, 720), bg_rgb)
    if speaker_scene:
        sp = ImageOps.fit(Image.open(str(speaker_scene)).convert("RGB"), (700, 720),
                          method=Image.Resampling.LANCZOS)
        sp = ImageEnhance.Contrast(sp).enhance(1.08)
        sp = ImageEnhance.Color(sp).enhance(1.1)
        sp = ImageEnhance.Sharpness(sp).enhance(1.3)
        cut = cutout_speaker(sp)
        if cut is not None:
            canvas.paste(cut, (580, 0), cut)
        else:
            canvas.paste(sp, (580, 0))
        # Abdunklung zum Text hin
        shade = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shade)
        for x in range(420, 760):
            alpha = int(210 * (1 - (x - 420) / 340))
            sd.line([(x, 0), (x, 720)], fill=bg_rgb + (alpha,))
        sd.rectangle((0, 0, 420, 720), fill=bg_rgb + (255,))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), shade).convert("RGB")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, 1280, 12), fill=primary_rgb)
    draw.rectangle((56, 120, 70, 560), fill=accent_rgb)
    title_font = load_pillow_font(92, bold=True)
    y = 130
    for line in wrap_text_lines(draw, _short_thumb_title(thumb_title), title_font, 500, max_lines=4):
        draw.text((100, y), line, fill=fg_rgb, font=title_font)
        y += 104
    if church:
        draw.text((100, 620), church.upper()[:26], fill=accent_rgb,
                  font=load_pillow_font(30, bold=True))
    path_b = out_dir / "Sermon_Thumbnail_Variante_B.jpg"
    canvas.save(str(path_b), format="JPEG", quality=95)
    variants.append({"file": path_b.name, "label": "B · Groß & klar",
                     "description": "Wenige große Wörter, Sprecher groß"})

    # --- Variante C: ruhig mit Bibelstelle ---
    canvas = Image.new("RGB", (1280, 720), bg_rgb)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, 1280, 12), fill=accent_rgb)
    draw.rectangle((0, 708, 1280, 720), fill=primary_rgb)
    headline = (ref or "").strip() or _short_thumb_title(thumb_title, 3)
    head_font = load_pillow_font(104, bold=True)
    y = 170
    for line in wrap_text_lines(draw, headline, head_font, 820, max_lines=2):
        draw.text((90, y), line, fill=fg_rgb, font=head_font)
        y += 118
    sub = _short_thumb_title(thumb_title, 5) if ref else church
    if sub:
        draw.text((94, y + 24), sub, fill=accent_rgb, font=load_pillow_font(42, bold=True))
    if speaker_scene:
        sp = ImageOps.fit(Image.open(str(speaker_scene)).convert("RGB"), (300, 300),
                          method=Image.Resampling.LANCZOS)
        cut = cutout_speaker(sp)
        if cut is not None:
            canvas.paste(cut, (900, 330), cut)
        else:
            mask = Image.new("L", (300, 300), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, 300, 300), radius=36, fill=255)
            canvas.paste(sp, (900, 330), mask)
            draw.rounded_rectangle((900, 330, 1200, 630), radius=36, outline=accent_rgb, width=5)
    if church:
        draw.text((94, 620), church.upper()[:26], fill=(203, 213, 225),
                  font=load_pillow_font(28, bold=True))
    path_c = out_dir / "Sermon_Thumbnail_Variante_C.jpg"
    canvas.save(str(path_c), format="JPEG", quality=95)
    variants.append({"file": path_c.name, "label": "C · Ruhig",
                     "description": "Bibelstelle groß, viel Weißraum"})
    path_a = out_dir / "Sermon_Thumbnail_Variante_A.jpg"
    build_custom_thumbnail(best_scene, path_a, thumb_title, tpl_path=tpl_path)
    variants.insert(0, {"file": path_a.name, "label": "A · Klassisch",
                        "description": "Sprecher und Titelpanel"})
    return variants


def build_vertical_filter(src, d, clip_start, clip_dur, preview=False):
    settings = get_settings()
    ff = get_ffmpeg()
    # Bildfüllende Versfolie im Short: Der 9:16-Ausschnitt würde den
    # Text abschneiden. Stattdessen ruhiger Branding-Hintergrund –
    # Vers-Karte oben und Untertitel unten bleiben wie gehabt.
    try:
        bounds = media_ai.detect_slide_bounds(src, ff, clip_start, clip_dur)
    except Exception:
        bounds = None
    if bounds and bounds[1] - bounds[0] > 0.75:
        w, h = PREVIEW_SHORT_SIZE if preview else FINAL_SHORT_SIZE
        bg = (get_brand().get("colors", {}).get("short_bg") or "#0f172a").lstrip("#")
        print("[Short] Bildfüllende Folie erkannt: wird überdeckt, Vers-Karte + Untertitel bleiben.", flush=True)
        return (f"crop=ih*9/16:ih:(iw-ow)/2:0,scale={w}:{h}:flags=lanczos,"
                f"drawbox=x=0:y=0:w=iw:h=ih:color=0x{bg}:t=fill,"
                "setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709")
    if settings.get("face_tracking_enabled", True):
        try:
            allow_dl = bool(settings.get("ai_allow_model_download", False))
            face_model = media_ai.ensure_face_model(MODELS_DIR, allow_download=allow_dl)
            if face_model and face_model.exists():
                centers = media_ai.track_speaker_centers(src, ff, clip_start, clip_dur, face_model, d)
                if centers:
                    bounds = media_ai.detect_slide_bounds(src, ff, clip_start, clip_dur)
                    if bounds:
                        centers = media_ai.clamp_centers_to_slide(centers, bounds)
                        print(f"[Short] Folien-Kante bei {bounds[0]:.2f}–{bounds[1]:.2f}: Tracking stoppt davor.", flush=True)
                    return media_ai.vertical_crop_filter(centers, PREVIEW_SHORT_SIZE[0] if preview else 1080)
        except Exception:
            pass
    w, h = PREVIEW_SHORT_SIZE if preview else FINAL_SHORT_SIZE
    return f"crop=ih*9/16:ih:(iw-ow)/2:0,scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"



def tighten_short_source(src, d, clip_start, clip_dur, job=None):
    """Denkpausen im Short kürzen: Pausen > 0,9 s auf 0,35 s straffen,
    isolierte Füllwörter (ähm/äh) entfernen. Gibt (Datei, Ordner mit
    umgerechneten Wortzeiten, neue Dauer, gesparte Sekunden) oder None."""
    if not get_settings().get("short_tighten_enabled", True):
        return None
    words = load_word_timestamps(d)
    clip_end = clip_start + clip_dur
    inside = [w for w in words if clip_start <= w["start"] < clip_end]
    if len(inside) < 4:
        return None
    cuts = []  # (start, end) relativ zum Clip, die entfernt werden
    for prev, nxt in zip(inside, inside[1:]):
        gap_start = float(prev.get("end", prev["start"]))
        gap = float(nxt["start"]) - gap_start
        if gap > 0.9:
            cuts.append((gap_start - clip_start + 0.2, float(nxt["start"]) - clip_start - 0.15))
    for w in inside:
        if w["word"].strip(".,!?").lower() in ("ähm", "äh", "aehm"):
            cuts.append((float(w["start"]) - clip_start - 0.05,
                         float(w.get("end", w["start"] + 0.3)) - clip_start + 0.05))
    cuts = [(max(0.0, a), min(clip_dur, b)) for a, b in cuts if b - a > 0.25]
    if not cuts:
        return None
    cuts.sort()
    merged = []
    for a, b in cuts:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    keeps, cursor = [], 0.0
    for a, b in merged:
        if a > cursor + 0.1:
            keeps.append((cursor, a))
        cursor = max(cursor, b)
    if clip_dur > cursor + 0.1:
        keeps.append((cursor, clip_dur))
    if len(keeps) < 2:
        return None
    saved = clip_dur - sum(b - a for a, b in keeps)
    if saved < 0.5:
        return None
    out_dir = Path(d) / f"tight_{int(clip_start * 10)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "tightened.mp4"
    parts, labels = [], []
    for i, (a, b) in enumerate(keeps):
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}];"
                     f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    fc = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(keeps)}:v=1:a=1[vout][aout]"
    cmd = [get_ffmpeg(), "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src),
           "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
           "-c:a", "aac", "-b:a", "192k", str(out_file)]
    try:
        run_ffmpeg_with_logging(cmd, job, "Denkpausen werden gestrafft …", 76, 78,
                                total_duration=clip_dur)
    except Exception:
        return None
    if not out_file.exists():
        return None
    # Wortzeiten auf die gestraffte Zeitachse umrechnen (für Untertitel)
    def remap(t):
        rel = t - clip_start
        removed = sum(max(0.0, min(rel, b) - a) for a, b in merged if rel > a)
        return max(0.0, rel - removed)
    new_words = [{"start": remap(w["start"]), "end": remap(float(w.get("end", w["start"]))),
                  "word": w["word"]} for w in inside
                 if w["word"].strip(".,!?").lower() not in ("ähm", "äh", "aehm")]
    (out_dir / "words.json").write_text(json.dumps(new_words, ensure_ascii=False), encoding="utf-8")
    return out_file, out_dir, clip_dur - saved, saved

def render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92, preview=False):
    ff = get_ffmpeg()
    clip_start = float(chosen_cand["start_sec"]) if chosen_cand else min(60.0, max(0.0, total_dur * 0.2))
    requested_dur = None
    if chosen_cand and chosen_cand.get("end_sec") is not None:
        span = float(chosen_cand["end_sec"]) - clip_start
        if span >= 5.0:
            requested_dur = min(60.0, span)
    clip_dur = min(requested_dur or 60.0, max(5.0, total_dur - clip_start))
    # Denkpausen straffen, damit sich der Short nicht lang anfühlt
    tightened = tighten_short_source(src, d, clip_start, clip_dur, job=job)
    if tightened:
        src, d, clip_dur, saved = tightened
        clip_start = 0.0
        if job is not None:
            job["msg"] = f"Denkpausen gestrafft (−{saved:.1f} s) …"
    profile = get_quality_profile(preview=preview)
    # Shorts: kein Video-Fade (erster Frame muss sofort sitzen), nur kurze
    # Audio-Fades gegen Klicken; Lautheit wie bei der Langversion.
    audio_filter = build_audio_filter(src, clip_start, clip_dur, job=job, fade_in=0.05, fade_out=0.3)
    audio_args = (["-af", audio_filter] if audio_filter else []) + audio_encode_args(profile)
    hook_title = ""
    if chosen_cand:
        hook_title = ""  # kein Short-Titel im Bild (steht in der Beschreibung)
    captions_ass = build_short_captions_ass(d, clip_start, clip_dur, hook_title=hook_title)
    captions_filter = _subtitles_filter(captions_ass) if captions_ass else ""
    if chosen_cand and chosen_cand.get("use_brand_overlay"):
        # Vers nur als kleines Fenster über dem Sprecher und nur kurz am
        # Anfang – danach gehört der Short dem Sprecher, nicht der Folie.
        overlay_img = d / f"short_verse_card_{int(clip_start * 10)}.png"
        render_short_verse_card(chosen_cand.get("label", ""), chosen_cand.get("text", ""), overlay_img)
        sw, sh = PREVIEW_SHORT_SIZE if preview else FINAL_SHORT_SIZE
        verse_secs = max(3.0, min(6.0, clip_dur / 3.0))
        base_vf = build_vertical_filter(src, d, clip_start, clip_dur, preview=preview)
        fc = (f"[0:v]{base_vf}[base];"
              f"[1:v]scale={sw}:{sh}:flags=lanczos,format=rgba,"
              f"fade=t=in:st=0:d=0.4:alpha=1,fade=t=out:st={verse_secs - 0.5:.2f}:d=0.5:alpha=1[card];"
              f"[base][card]overlay=0:0:enable='between(t,0,{verse_secs:.2f})'[v]")
        if captions_filter:
            fc += f";[v]{captions_filter}[vout]"
            vmap = "[vout]"
        else:
            vmap = "[v]"
        cmd = [ff, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src),
               "-loop", "1", "-framerate", "25", "-t", f"{clip_dur}", "-i", str(overlay_img),
               "-filter_complex", fc, "-map", vmap, "-map", "0:a?"] + video_encode_args(profile) + audio_args + ["-movflags", "+faststart", str(out_short)]
    else:
        vf = build_vertical_filter(src, d, clip_start, clip_dur, preview=preview)
        if captions_filter:
            vf += "," + captions_filter
        cmd = [ff, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-vf", vf] + video_encode_args(profile) + audio_args + ["-movflags", "+faststart", str(out_short)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_short"), start_pct, end_pct, total_duration=clip_dur)
    append_endcard(out_short, "short", 2.5, job=job, work_dir=d)


def long_follow_filter(src, session_dir, trim_start, duration, preview=False):
    """Sanftes Folgen im Langvideo: leichter Zoom (12 %), ruhiges Schwenken.

    Sprecherposition alle 4 s messen, stark glätten, nur einen Teil der
    Abweichung ausgleichen und den Schwenk auf ±6 % Bildbreite begrenzen.
    So bleibt die Qualität gut und das Bild wirkt wie eine ruhige Kamera,
    nicht wie ein digitaler Zoom-Flug. Ohne Gesicht: None (normaler Filter).
    """
    settings = get_settings()
    if not settings.get("long_speaker_follow_enabled", True) or not session_dir:
        return None
    # Auch bei Nicht-16:9-Quellen folgen (füllend skalieren statt Balken)
    try:
        allow_dl = bool(settings.get("ai_allow_model_download", False))
        face_model = media_ai.ensure_face_model(MODELS_DIR, allow_download=allow_dl)
        if not face_model or not face_model.exists():
            return None
        profile = media_ai.track_speaker_profile(
            src, get_ffmpeg(), trim_start, duration, face_model, session_dir, fps="1/4")
        centers = profile["centers"]
        face_ratio = profile.get("face_height_ratio")
    except Exception:
        return None
    if not centers or len(centers) < 3:
        return None
    # Stark glätten (ruhige Kamera) + Totzone um die Mitte
    smoothed, current = [], centers[0]
    for center in centers:
        current = current * 0.62 + center * 0.38
        offset = current - 0.5
        if abs(offset) < 0.015:
            offset = 0.0
        smoothed.append(max(-0.15, min(0.15, offset * 0.95)))
    # Auch bei mittigem Sprecher leicht zoomen: Person wirkt näher,
    # statt viel Raum um sie herum zu zeigen.
    w, h = PREVIEW_LONG_SIZE if preview else FINAL_LONG_SIZE
    # Adaptiver Zoom statt Festwert: Ziel ist eine einheitliche
    # Sprechergröße (Gesicht ca. 20 % der Bildhöhe), egal ob die
    # Aufnahme schon gezoomt war oder viel Raum zeigt. Median über
    # die ganze Predigt, geglättet mit früheren Läufen (Verlauf).
    zoom = 1.28
    if face_ratio and face_ratio > 0.02:
        zoom = max(1.18, min(1.55, 0.24 / face_ratio))
        try:
            hist_file = CONFIG_DIR / "zoom_history.json"
            history = []
            if hist_file.exists():
                history = [float(v) for v in json.loads(hist_file.read_text(encoding="utf-8"))][-9:]
            if history:
                zoom = zoom * 0.7 + (sum(history) / len(history)) * 0.3
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            hist_file.write_text(json.dumps((history + [round(zoom, 3)])[-10:]), encoding="utf-8")
        except Exception:
            pass
    zoom_w, zoom_h = int(w * zoom) // 2 * 2, int(h * zoom) // 2 * 2
    # Schwenk per sendcmd alle 0,5 s interpoliert an crop übergeben
    cmd_file = Path(session_dir) / "long_follow_sendcmd.txt"
    lines = []
    steps = int(duration * 2) + 1
    for step in range(steps):
        t = step * 0.5
        pos = min(len(smoothed) - 1, t / 4.0)
        lo = int(pos)
        hi = min(len(smoothed) - 1, lo + 1)
        offset = smoothed[lo] + (smoothed[hi] - smoothed[lo]) * (pos - lo)
        x = int((zoom_w - w) / 2 + offset * zoom_w)
        x = max(0, min(zoom_w - w, x))
        lines.append(f"{t:.1f} crop x {x};")
    cmd_file.write_text("\n".join(lines), encoding="utf-8")
    fades = video_fade_filter(duration)
    sendcmd_path = str(cmd_file).replace("\\", "/").replace(":", "\\:")
    return (f"[0:v]scale={zoom_w}:{zoom_h}:force_original_aspect_ratio=increase:flags={"fast_bilinear" if preview else "lanczos"},"
            f"crop={zoom_w}:{zoom_h},"
            f"sendcmd=f='{sendcmd_path}',crop={w}:{h}:x={(zoom_w - w) // 2}:y={int((zoom_h - h) * 0.22)},"
            "setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
            + fades + "[vout]")


def long_video_filter(src, duration, preview=False):
    """16:9-Filter: bei 16:9-Quellen direkt skalieren, sonst unscharfer
    Hintergrund aus dem Video selbst statt schwarzer Balken."""
    fades = video_fade_filter(duration)
    w, h = PREVIEW_LONG_SIZE if preview else FINAL_LONG_SIZE
    # Vorschau schnell skalieren (wie im Tracking-Pfad), final bleibt Lanczos.
    scale_flags = "fast_bilinear" if preview else "lanczos"
    size = probe_video_size(src)
    if size and abs(size[0] / max(1, size[1]) - 16 / 9) < 0.02:
        return (f"[0:v]scale={w}:{h}:flags={scale_flags},setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" + fades + "[vout]")
    # Immer voll ausgefülltes 16:9: Quelle füllend skalieren und mittig
    # beschneiden statt Balken – das Bild füllt den ganzen Rahmen.
    return (
        f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase:flags={scale_flags},"
        f"crop={w}:{h},setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
        + fades + "[vout]"
    )


def render_long_video(src, out_main, trim_start, active_dur, job, ui_lang, start_pct=10, end_pct=74,
                      segments=None, session_dir=None, intro_title=None, preview=False):
    ff = get_ffmpeg()
    profile = get_quality_profile(preview=preview)
    audio_filter = build_audio_filter(src, trim_start, active_dur, job=job)
    overlays = verse_lower_third_overlays(segments, session_dir, trim_start, active_dur, src=src) \
        if session_dir else []
    if session_dir:
        for extra in (speaker_lower_third_overlay(session_dir, active_dur),
                      logo_corner_overlay(session_dir, active_dur)):
            if extra:
                overlays.append(extra)
    video_filter = long_follow_filter(src, session_dir, trim_start, active_dur, preview=preview) \
        or long_video_filter(src, active_dur, preview=preview)
    overlay_inputs = []
    if overlays:
        video_filter = video_filter.replace("[vout]", "[vbase]")
        prev = "vbase"
        for idx, (png, start, end) in enumerate(overlays):
            overlay_inputs += ["-loop", "1", "-t", f"{active_dur}", "-i", str(png)]
            fade_out_start = max(start + 0.4, end - 0.4)
            lw, lh = PREVIEW_LONG_SIZE if preview else FINAL_LONG_SIZE
            video_filter += (
                f";[{idx + 1}:v]scale={lw}:{lh},format=rgba,"
                f"fade=t=in:st={start}:d=0.4:alpha=1,"
                f"fade=t=out:st={fade_out_start}:d=0.4:alpha=1[lt{idx}];"
                f"[{prev}][lt{idx}]overlay=0:0:enable='between(t,{start},{end})'"
            )
            prev = f"vlt{idx}"
            video_filter += f"[{prev}]"
        video_filter += f";[{prev}]null[vout]"
    # Keine erzwungene Framerate mehr: die Original-Framerate bleibt erhalten,
    # sonst ruckelt es bei 30/50-fps-Aufnahmen.
    cmd = [ff, "-y", "-ss", f"{trim_start}", "-t", f"{active_dur}", "-i", str(src)]
    cmd += overlay_inputs
    cmd += ["-filter_complex", video_filter, "-map", "[vout]", "-map", "0:a?"]
    cmd += video_encode_args(profile)
    if audio_filter:
        cmd += ["-af", audio_filter] + audio_encode_args(profile)
    cmd += ["-movflags", "+faststart", str(out_main)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_split"), start_pct, end_pct, total_duration=active_dur)
    if intro_title:
        prepend_intro_card(out_main, intro_title, job=job, work_dir=session_dir)
    append_endcard(out_main, "long", 5.0, job=job, work_dir=session_dir)

def render_endcard_image(kind, out_path):
    """Endcard im Gemeinde-Branding (16:9 Langversion oder 9:16 Short).

    Langversion: Dank + Hinweis auf weitere Predigten. Short: Hinweis
    auf die ganze Predigt auf dem Kanal – das ist der eigentliche
    Zweck eines Shorts. Keine nachgebauten Buttons, die nicht klickbar
    wären; YouTube-Endscreens lassen sich im Studio darüberlegen.
    """
    from PIL import Image, ImageDraw
    brand = get_brand()
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    church = (brand.get("church_name") or "").strip()
    if kind == "short":
        width, height = 1080, 1920
        title, subtitle = "Die ganze Predigt", "findest du auf unserem YouTube-Kanal"
    else:
        width, height = 1920, 1080
        title, subtitle = "Danke fürs Zuschauen!", "Weitere Predigten findest du auf unserem YouTube-Kanal"
    img = Image.new("RGB", (width, height), bg_rgb)
    draw = ImageDraw.Draw(img)
    # Akzentbalken oben und unten
    draw.rectangle((0, 0, width, 14), fill=primary_rgb)
    draw.rectangle((0, height - 14, width, height), fill=accent_rgb)
    title_font = load_pillow_font(84 if kind == "long" else 76, bold=True)
    sub_font = load_pillow_font(44 if kind == "long" else 46, bold=False)
    church_font = load_pillow_font(38, bold=True)
    link_font = load_pillow_font(32, bold=False)
    center_y = height // 2
    logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
    if logo_path:
        logo = Image.open(str(logo_path)).convert("RGBA")
        logo.thumbnail((360, 180))
        img.paste(logo, ((width - logo.width) // 2, center_y - 340), logo)
    def centered(text, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) // 2, y), text, fill=fill, font=font)
    centered(title, center_y - 120, title_font, fg_rgb)
    centered(subtitle, center_y + 10, sub_font, accent_rgb)
    if church:
        centered(church, center_y + 150, church_font, fg_rgb)
    links = [x for x in (brand.get("website_url"), brand.get("instagram_url"), brand.get("youtube_url")) if x]
    if kind == "short" and brand.get("youtube_url"):
        centered(brand["youtube_url"].replace("https://www.", "").replace("https://", ""),
                 center_y + 225, link_font, (203, 213, 225))
    if links and kind == "long":
        centered("  ·  ".join(links), center_y + 230, link_font, (203, 213, 225))
    img.save(str(out_path), format="JPEG", quality=92)
    return out_path


def _probe_fps(src):
    m = re.search(r"Video:.*? (\d+(?:\.\d+)?) fps", _probe_stderr(src))
    return float(m.group(1)) if m else 25.0


def render_intro_card_image(title, out_path):
    """Titelkarte für den Anfang der Langversion (Predigttitel + Gemeinde)."""
    from PIL import Image, ImageDraw
    brand = get_brand()
    bg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_bg"), (15, 23, 42))
    primary_rgb = hex_to_rgb(brand.get("colors", {}).get("primary"), (79, 70, 229))
    accent_rgb = hex_to_rgb(brand.get("colors", {}).get("secondary"), (56, 189, 248))
    fg_rgb = hex_to_rgb(brand.get("colors", {}).get("short_fg"), (248, 250, 252))
    church = (brand.get("church_name") or "").strip()
    width, height = 1920, 1080
    img = Image.new("RGB", (width, height), bg_rgb)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width, 14), fill=primary_rgb)
    draw.rectangle((0, height - 14, width, height), fill=accent_rgb)
    title_font = load_pillow_font(76, bold=True)
    church_font = load_pillow_font(40, bold=True)
    label_font = load_pillow_font(34, bold=True)
    center_y = height // 2
    logo_path = BASE / brand["logo_file"] if brand.get("logo_file") and (BASE / brand["logo_file"]).exists() else None
    if logo_path:
        logo = Image.open(str(logo_path)).convert("RGBA")
        logo.thumbnail((340, 170))
        img.paste(logo, ((width - logo.width) // 2, center_y - 360), logo)
    def centered(text, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) // 2, y), text, fill=fill, font=font)
    centered("PREDIGT", center_y - 190, label_font, accent_rgb)
    clean_title = " ".join(str(title or "Predigt").split("|")[0].split()) or "Predigt"
    lines = wrap_text_lines(draw, clean_title, title_font, 1500, max_lines=3)
    y = center_y - 120
    for line in lines:
        centered(line, y, title_font, fg_rgb)
        y += 96
    if church:
        centered(church, y + 30, church_font, accent_rgb)
    img.save(str(out_path), format="JPEG", quality=92)
    return out_path


INTRO_CARD_DURATION = 3.0


def _attach_card(video_path, card_img, duration, work, position="end", fade="in"):
    """Karte vor/hinter ein Video setzen (Concat ohne Re-Encode des Hauptteils)."""
    video_path = Path(video_path)
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    profile = get_quality_profile()
    stem = Path(card_img).stem + "_" + Path(video_path).stem
    card_clip = work / f"{stem}_clip.mp4"
    merged = work / f"{stem}_merged.mp4"
    fps = _probe_fps(video_path)
    size = probe_video_size(video_path) or (1920, 1080)
    fade_filter = f"fade=t=in:st=0:d=0.4" if fade == "in" else \
        f"fade=t=out:st={max(0.0, duration - 0.4):.2f}:d=0.4"
    vf = (f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1,format=yuv420p,"
          "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
          + fade_filter)
    cmd = [get_ffmpeg(), "-y", "-loop", "1", "-framerate", f"{fps}", "-t", f"{duration}",
           "-i", str(card_img)]
    with_audio = has_audio_stream(video_path)
    if with_audio:
        cmd += ["-f", "lavfi", "-t", f"{duration}", "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-map", "0:v", "-map", "1:a"]
    cmd += ["-vf", vf] + video_encode_args(profile)
    if with_audio:
        cmd += audio_encode_args(profile)
    cmd += ["-movflags", "+faststart", str(card_clip)]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    order = [card_clip, video_path] if position == "start" else [video_path, card_clip]
    list_file = work / f"{stem}_concat.txt"
    list_file.write_text("".join(f"file '{p.resolve()}'\n" for p in order), encoding="utf-8")
    # Concat per Copy kann Zeitstempel/Edit-Lists hinterlassen, die manche
    # Browser als Dauer 0:00 anzeigen. Deshalb Zeitstempel neu erzeugen,
    # negative Startzeiten auf 0 ziehen und moov an den Anfang (faststart).
    subprocess.run(
        [get_ffmpeg(), "-y", "-fflags", "+genpts", "-f", "concat", "-safe", "0",
         "-i", str(list_file), "-map", "0:v", "-map", "0:a?", "-c", "copy",
         "-avoid_negative_ts", "make_zero", "-video_track_timescale", "30000",
         "-movflags", "+faststart", str(merged)],
        check=True, capture_output=True, text=True, timeout=300)
    shutil.move(str(merged), str(video_path))
    return True


def normalize_mp4_container(video_path):
    """MP4-Container ohne Re-Encode normalisieren (Dauer/Metadaten reparieren).

    Billig (nur Kopieren), macht die Datei aber in Browsern zuverlässig
    abspielbar: frische Zeitstempel, Start bei 0, moov vorne.
    """
    video_path = Path(video_path)
    tmp = video_path.with_suffix(".normalized.mp4")
    try:
        subprocess.run(
            [get_ffmpeg(), "-y", "-fflags", "+genpts", "-i", str(video_path),
             "-map", "0:v", "-map", "0:a?", "-c", "copy",
             "-avoid_negative_ts", "make_zero", "-video_track_timescale", "30000",
             "-movflags", "+faststart", str(tmp)],
            check=True, capture_output=True, text=True, timeout=600)
        if tmp.exists() and tmp.stat().st_size > 0 and probe(tmp) > 0:
            shutil.move(str(tmp), str(video_path))
            return True
    except Exception:
        pass
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    return False


def append_endcard(video_path, kind, duration, job=None, work_dir=None):
    """Endcard anhängen. Schlägt das fehl, bleibt das Original unverändert –
    eine fehlende Endcard darf nie den ganzen Lauf kaputt machen."""
    if not get_settings().get("endcard_enabled", True):
        return False
    work = Path(work_dir) if work_dir else Path(video_path).parent
    try:
        card_img = work / f"endcard_{kind}_{Path(video_path).stem}.jpg"
        work.mkdir(parents=True, exist_ok=True)
        from .library import active_element_path
        saved = active_element_path(f"endcard_{kind}")
        if saved:
            shutil.copy(str(saved), str(card_img))
        else:
            render_endcard_image(kind, card_img)
        return _attach_card(video_path, card_img, duration, work, position="end", fade="in")
    except Exception:
        return False


def prepend_intro_card(video_path, title, job=None, work_dir=None):
    """Titelkarte (3 s) vor die Langversion setzen."""
    if not get_settings().get("intro_card_enabled", True):
        return False
    work = Path(work_dir) if work_dir else Path(video_path).parent
    try:
        card_img = work / "intro_card.jpg"
        work.mkdir(parents=True, exist_ok=True)
        from .library import active_element_path
        saved = active_element_path("intro")
        if saved:
            shutil.copy(str(saved), str(card_img))
        else:
            render_intro_card_image(title, card_img)
        return _attach_card(video_path, card_img, INTRO_CARD_DURATION, work,
                            position="start", fade="out")
    except Exception:
        return False

def apply_long_slide_overlay(src_long, slide_img, start_sec, end_sec, job, start_pct=15, end_pct=70):
    ff = get_ffmpeg()
    profile = get_quality_profile()
    tmp_out = OUT / "Sermon_Longversion_16x9_patched.mp4"
    vf = f"[1:v]scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=rgba[ov];[0:v][ov]overlay=0:0:enable='between(t,{start_sec},{end_sec})',format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709[vout]"
    # Audio bleibt kopiert: sie wurde beim Rendern der Langversion bereits
    # gemastert und darf nicht noch einmal durch die Kette laufen.
    cmd = [ff, "-y", "-i", str(src_long), "-loop", "1", "-i", str(slide_img), "-filter_complex", vf, "-map", "[vout]", "-map", "0:a?"] + video_encode_args(profile) + ["-c:a", "copy", "-movflags", "+faststart", str(tmp_out)]
    run_ffmpeg_with_logging(cmd, job, "Blende fehlende Folie in 16:9 ein...", start_pct, end_pct, total_duration=end_sec - start_sec)
    shutil.move(str(tmp_out), str(src_long))
