"""QC-Bericht vor dem Upload: die peinlichen Fehler finden, bevor YouTube es tut.

Geprüft werden Lautheit/True Peak der Langversion, Schwarzbild- und
lange Stille-Stellen, Formate und Längen der Shorts, Untertitel,
Kapitelmarken und Thumbnail-Dateien. Ergebnis ist eine Liste von
Prüfpunkten mit Status ok/warn/info für die Review-Anzeige.
"""

import json
import re
import subprocess
from pathlib import Path

from .config import OUT, get_settings
from .rendering import get_ffmpeg, has_audio_stream, probe, probe_video_size, _probe_fps


def _check(label, status, detail):
    return {"label": label, "status": status, "detail": detail}


def _run_ffmpeg(args, job=None, timeout=600):
    if job is not None and job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return result.stderr or ""
    except Exception:
        return ""


def _measure_output_loudness(path, job=None):
    stderr = _run_ffmpeg(
        [get_ffmpeg(), "-hide_banner", "-nostats", "-i", str(path), "-vn",
         "-af", "loudnorm=I=-14:TP=-1:LRA=11:print_format=json", "-f", "null", "-"],
        job=job)
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(stderr[start:end + 1])
        return float(data["input_i"]), float(data["input_tp"])
    except Exception:
        return None


def _detect_segments(path, filter_expr, start_pattern, end_pattern, job=None):
    stderr = _run_ffmpeg(
        [get_ffmpeg(), "-hide_banner", "-nostats", "-i", str(path),
         "-vf" if "blackdetect" in filter_expr else "-af", filter_expr,
         "-f", "null", "-"], job=job)
    starts = [float(x) for x in re.findall(start_pattern, stderr)]
    ends = [float(x) for x in re.findall(end_pattern, stderr)]
    segments = []
    for i, start in enumerate(starts):
        end = ends[i] if i < len(ends) else start
        segments.append((start, end))
    return segments


def _fmt_time(seconds):
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def build_qc_report(plan, job=None):
    plan = plan or {}
    checks = []
    long_path = OUT / "Sermon_Longversion_16x9.mp4"
    if not long_path.exists():
        return [_check("Langversion", "warn", "Datei fehlt noch – erst rendern.")]
    duration = probe(long_path)
    size = probe_video_size(long_path)
    fps = _probe_fps(long_path)
    checks.append(_check(
        "Langversion Format",
        "ok" if size == (1920, 1080) else "warn",
        f"{size[0]}×{size[1]}, {fps:.0f} fps, {_fmt_time(duration)} Min., "
        f"{long_path.stat().st_size / 1e6:.0f} MB" if size else "Auflösung unbekannt"))

    if has_audio_stream(long_path):
        loud = _measure_output_loudness(long_path, job=job)
        if loud:
            lufs, true_peak = loud
            checks.append(_check(
                "Lautstärke",
                "ok" if -16.5 <= lufs <= -11.5 else "warn",
                f"{lufs:.1f} LUFS (YouTube-Ziel ca. -14)"))
            checks.append(_check(
                "Übersteuerung",
                "ok" if true_peak <= -0.5 else "warn",
                f"True Peak {true_peak:.1f} dB" +
                ("" if true_peak <= -0.5 else " – Clipping möglich")))
        else:
            checks.append(_check("Lautstärke", "info", "Messung nicht möglich"))
    else:
        checks.append(_check("Tonspur", "warn", "Langversion hat keine Tonspur"))

    # Schwarzbild / lange Stille, Titel- und Endcard ausgenommen
    margin_start = 4.0 if get_settings().get("intro_card_enabled", True) else 1.0
    margin_end = duration - (6.0 if get_settings().get("endcard_enabled", True) else 1.0)
    black = [(s, e) for s, e in _detect_segments(
        long_path, "blackdetect=d=2:pix_th=0.10",
        r"black_start:([\d.]+)", r"black_end:([\d.]+)", job=job)
        if e > margin_start and s < margin_end]
    checks.append(_check(
        "Schwarzbild",
        "ok" if not black else "warn",
        "Keine längeren Schwarzbild-Stellen" if not black else
        "; ".join(f"{_fmt_time(s)}–{_fmt_time(e)}" for s, e in black[:4])))
    silence = [(s, e) for s, e in _detect_segments(
        long_path, "silencedetect=noise=-45dB:d=8",
        r"silence_start: ([\d.]+)", r"silence_end: ([\d.]+)", job=job)
        if e > margin_start and s < margin_end]
    checks.append(_check(
        "Lange Stille",
        "ok" if not silence else "warn",
        "Keine Stille über 8 s" if not silence else
        "; ".join(f"{_fmt_time(s)}–{_fmt_time(e)}" for s, e in silence[:4])))

    rendered = plan.get("rendered_shorts") or []
    if rendered:
        details = []
        status = "ok"
        for sh in rendered:
            path = OUT / sh["file"]
            if not path.exists():
                status = "warn"
                details.append(f"{sh['label']}: fehlt")
                continue
            dur = probe(path)
            details.append(f"{sh['label']}: {dur:.0f} s")
            if dur > 65:
                status = "warn"
        checks.append(_check(f"Shorts ({len(rendered)})", status, " · ".join(details)))
    else:
        checks.append(_check("Shorts", "info", "Noch keine Shorts gerendert"))

    srt = OUT / "Sermon_Untertitel.srt"
    if srt.exists():
        entries = srt.read_text(encoding="utf-8", errors="ignore").count("-->")
        checks.append(_check("Untertitel (SRT)", "ok" if entries else "warn",
                              f"{entries} Einträge, bereit für YouTube"))
    else:
        checks.append(_check("Untertitel (SRT)", "info", "Keine SRT-Datei vorhanden"))

    chapters = plan.get("chapters") or []
    checks.append(_check(
        "Kapitelmarken",
        "ok" if len(chapters) >= 3 else "info",
        f"{len(chapters)} Marken in der Beschreibung" if len(chapters) >= 3
        else "Weniger als 3 Stellen erkannt – keine Kapitel"))

    variants = plan.get("thumbnail_variants") or []
    thumb_files = [v["file"] for v in variants] or ["Sermon_Thumbnail_Custom.jpg"]
    existing = [f for f in thumb_files if (OUT / f).exists()]
    oversized = [f for f in existing if (OUT / f).stat().st_size > 2_000_000]
    checks.append(_check(
        "Thumbnail",
        "ok" if existing and not oversized else "warn",
        f"{len(existing)} Variante(n) bereit" if existing and not oversized
        else ("Über 2 MB (YouTube-Limit): " + ", ".join(oversized) if oversized
              else "Kein Thumbnail vorhanden")))
    return checks
