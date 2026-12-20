"""FFmpeg discovery, video probing, overlays, custom thumbnails, and 9:16 YuNet face-tracked short rendering."""

import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import media_ai

from .config import BASE, MODELS_DIR, OUT, get_brand, get_msg, get_settings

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
}

# YouTube normalisiert auf ca. -14 LUFS; wir liefern direkt in diesem Bereich,
# damit die Predigt nicht leiser wirkt als andere Videos.
LOUDNORM_TARGET = "I=-14:TP=-1.0:LRA=11"
# Hochpass gegen Brummen/Rumpeln + sanfte Kompression gegen Lautstärke-
# Sprünge zwischen leisen und lauten Stellen. Bewusst dezent eingestellt.
AUDIO_PRE_CHAIN = "highpass=f=70,acompressor=threshold=0.125:ratio=3:attack=20:release=250"


def get_quality_profile():
    name = str(get_settings().get("render_quality") or "high").lower()
    return QUALITY_PROFILES.get(name, QUALITY_PROFILES["high"])


def video_encode_args(profile=None):
    profile = profile or get_quality_profile()
    return [
        "-c:v", "libx264", "-preset", profile["preset"], "-crf", profile["crf"],
        "-profile:v", "high",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
    ]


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
    measured = _measure_loudness(src, start_sec, duration, job=job)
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


def build_custom_thumbnail(best_scene, out_custom, thumb_title, tpl_path=None):
    from PIL import Image, ImageDraw, ImageOps
    brand = get_brand()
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


def build_vertical_filter(src, d, clip_start, clip_dur):
    settings = get_settings()
    ff = get_ffmpeg()
    if settings.get("face_tracking_enabled", True):
        try:
            allow_dl = bool(settings.get("ai_allow_model_download", False))
            face_model = media_ai.ensure_face_model(MODELS_DIR, allow_download=allow_dl)
            if face_model and face_model.exists():
                centers = media_ai.track_speaker_centers(src, ff, clip_start, clip_dur, face_model, d)
                if centers:
                    return media_ai.vertical_crop_filter(centers, 1080)
        except Exception:
            pass
    return "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920:flags=lanczos,setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"


def render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92):
    ff = get_ffmpeg()
    clip_start = float(chosen_cand["start_sec"]) if chosen_cand else min(60.0, max(0.0, total_dur * 0.2))
    requested_dur = None
    if chosen_cand and chosen_cand.get("end_sec") is not None:
        span = float(chosen_cand["end_sec"]) - clip_start
        if span >= 5.0:
            requested_dur = min(60.0, span)
    clip_dur = min(requested_dur or 60.0, max(5.0, total_dur - clip_start))
    profile = get_quality_profile()
    # Shorts: kein Video-Fade (erster Frame muss sofort sitzen), nur kurze
    # Audio-Fades gegen Klicken; Lautheit wie bei der Langversion.
    audio_filter = build_audio_filter(src, clip_start, clip_dur, job=job, fade_in=0.05, fade_out=0.3)
    audio_args = (["-af", audio_filter] if audio_filter else []) + audio_encode_args(profile)
    if chosen_cand and chosen_cand.get("use_brand_overlay"):
        overlay_img = d / Path(chosen_cand["patched_slide_file"]).name if chosen_cand.get("patched_slide_file") else (d / "short_brand_layer.jpg")
        if not overlay_img.exists():
            render_brand_short_overlay_image(chosen_cand.get("label", ""), chosen_cand.get("text", ""), overlay_img)
        cmd = [ff, "-y", "-loop", "1", "-framerate", "25", "-t", f"{clip_dur}", "-i", str(overlay_img), "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-map", "0:v", "-map", "1:a?"] + video_encode_args(profile) + audio_args + ["-movflags", "+faststart", str(out_short)]
    else:
        vf = build_vertical_filter(src, d, clip_start, clip_dur)
        cmd = [ff, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-vf", vf] + video_encode_args(profile) + audio_args + ["-movflags", "+faststart", str(out_short)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_short"), start_pct, end_pct, total_duration=clip_dur)


def long_video_filter(src, duration):
    """16:9-Filter: bei 16:9-Quellen direkt skalieren, sonst unscharfer
    Hintergrund aus dem Video selbst statt schwarzer Balken."""
    fades = video_fade_filter(duration)
    size = probe_video_size(src)
    if size and abs(size[0] / max(1, size[1]) - 16 / 9) < 0.02:
        return ("[0:v]scale=1920:1080:flags=lanczos,setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" + fades + "[vout]")
    return (
        "[0:v]split=2[bg][fg];"
        "[bg]scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,"
        "crop=1920:1080,boxblur=24:6,eq=brightness=-0.08:saturation=0.85[bgb];"
        "[fg]scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos[fgs];"
        "[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" + fades + "[vout]"
    )


def render_long_video(src, out_main, trim_start, active_dur, job, ui_lang, start_pct=10, end_pct=74):
    ff = get_ffmpeg()
    profile = get_quality_profile()
    audio_filter = build_audio_filter(src, trim_start, active_dur, job=job)
    # Keine erzwungene Framerate mehr: die Original-Framerate bleibt erhalten,
    # sonst ruckelt es bei 30/50-fps-Aufnahmen.
    cmd = [ff, "-y", "-ss", f"{trim_start}", "-t", f"{active_dur}", "-i", str(src),
           "-filter_complex", long_video_filter(src, active_dur),
           "-map", "[vout]", "-map", "0:a?"]
    cmd += video_encode_args(profile)
    if audio_filter:
        cmd += ["-af", audio_filter] + audio_encode_args(profile)
    cmd += ["-movflags", "+faststart", str(out_main)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_split"), start_pct, end_pct, total_duration=active_dur)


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
