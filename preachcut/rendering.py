"""FFmpeg discovery, video probing, overlays, custom thumbnails, and 9:16 YuNet face-tracked short rendering."""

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
    return "crop=ih*9/16:ih:(iw-ow)/2:0,scale=1080:1920,setsar=1"


def render_short_clip(src, d, out_short, chosen_cand, total_dur, job, ui_lang, start_pct=76, end_pct=92):
    ff = get_ffmpeg()
    clip_start = float(chosen_cand["start_sec"]) if chosen_cand else min(60.0, max(0.0, total_dur * 0.2))
    requested_dur = None
    if chosen_cand and chosen_cand.get("end_sec") is not None:
        span = float(chosen_cand["end_sec"]) - clip_start
        if span >= 5.0:
            requested_dur = min(60.0, span)
    clip_dur = min(requested_dur or 60.0, max(5.0, total_dur - clip_start))
    if chosen_cand and chosen_cand.get("use_brand_overlay"):
        overlay_img = d / Path(chosen_cand["patched_slide_file"]).name if chosen_cand.get("patched_slide_file") else (d / "short_brand_layer.jpg")
        if not overlay_img.exists():
            render_brand_short_overlay_image(chosen_cand.get("label", ""), chosen_cand.get("text", ""), overlay_img)
        cmd = [ff, "-y", "-loop", "1", "-framerate", "25", "-t", f"{clip_dur}", "-i", str(overlay_img), "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-movflags", "+faststart", str(out_short)]
    else:
        vf = build_vertical_filter(src, d, clip_start, clip_dur)
        cmd = [ff, "-y", "-ss", f"{clip_start}", "-t", f"{clip_dur}", "-i", str(src), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-movflags", "+faststart", str(out_short)]
    run_ffmpeg_with_logging(cmd, job, get_msg(ui_lang, "rendering_short"), start_pct, end_pct, total_duration=clip_dur)


def render_long_video(src, out_main, trim_start, active_dur, job, ui_lang, start_pct=10, end_pct=74):
    ff = get_ffmpeg()
    fit_full = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    enc_fast = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
    run_ffmpeg_with_logging([ff, "-y", "-ss", f"{trim_start}", "-t", f"{active_dur}", "-i", str(src), "-vf", fit_full, "-r", "25"] + enc_fast + [str(out_main)], job, get_msg(ui_lang, "rendering_split"), start_pct, end_pct, total_duration=active_dur)


def apply_long_slide_overlay(src_long, slide_img, start_sec, end_sec, job, start_pct=15, end_pct=70):
    ff = get_ffmpeg()
    tmp_out = OUT / "Sermon_Longversion_16x9_patched.mp4"
    vf = f"[1:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=rgba[ov];[0:v][ov]overlay=0:0:enable='between(t,{start_sec},{end_sec})'[vout]"
    cmd = [ff, "-y", "-i", str(src_long), "-loop", "1", "-i", str(slide_img), "-filter_complex", vf, "-map", "[vout]", "-map", "0:a?", "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-c:a", "copy", "-movflags", "+faststart", str(tmp_out)]
    run_ffmpeg_with_logging(cmd, job, "Blende fehlende Folie in 16:9 ein...", start_pct, end_pct, total_duration=end_sec - start_sec)
    shutil.move(str(tmp_out), str(src_long))
