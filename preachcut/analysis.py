"""Speech/AV compatibility, Bible reference detection, verse splitting, and slide diagnostics."""

import json
import math
import re
from pathlib import Path

from .config import (
    CONFIG_DIR,
    SLIDE_DIAG_REPORT_FILE,
    SLIDE_FEEDBACK_FILE,
    SLIDE_FINGERPRINTS_FILE,
    SLIDE_MODEL_FILE,
    load_json_safe,
)


def check_whisper_av_compatibility():
    try:
        import av
        import faster_whisper  # noqa: F401
        ver_str = str(getattr(av, "__version__", "0"))
        parts = [int(x) for x in ver_str.split(".")[:2] if x.isdigit()]
        ver_tuple = (parts[0], parts[1] if len(parts) > 1 else 0) if parts else (0, 0)
        if not ((13, 0) <= ver_tuple < (16, 0)):
            raise RuntimeError(
                f"Inkompatible PyAV-Version ({ver_str}) erkannt. "
                "Bitte PreachCut über Start.bat / Start.command neu starten, damit av>=13,<16 installiert wird."
            )
    except ImportError as e:
        raise RuntimeError(f"Whisper-Abhängigkeit fehlt: {e}") from e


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


def _parse_spoken_number(toks, idx, units, tens):
    if idx >= len(toks):
        return None, idx
    tok = toks[idx][0]
    if tok.isdigit():
        return int(tok), idx + 1
    if tok in units:
        return int(units[tok]), idx + 1
    if tok in tens:
        val = int(tens[tok])
        if idx + 1 < len(toks) and toks[idx + 1][0] in units and int(units[toks[idx + 1][0]]) < 10:
            return val + int(units[toks[idx + 1][0]]), idx + 2
        return val, idx + 1
    if "und" in tok:
        left, right = tok.split("und", 1)
        if left in units and right in tens and int(units[left]) < 10:
            return int(tens[right]) + int(units[left]), idx + 1
    return None, idx


def find_refs(words, lang_config, custom_tags=None):
    single = {k.lower(): v for k, v in (lang_config.get("single_books") or {}).items()}
    numbered = {k.lower(): v for k, v in (lang_config.get("numbered_books") or {}).items()}
    ordinals = {k.lower(): int(v) for k, v in (lang_config.get("ordinals") or {}).items()}
    units = {k.lower(): int(v) for k, v in (lang_config.get("units") or {}).items()}
    tens = {k.lower(): int(v) for k, v in (lang_config.get("tens") or {}).items()}

    toks = [(m.group().lower(), t, wi) for wi, (t, w) in enumerate(words) for m in re.finditer(r"\d+|[^\W\d_]+|[,:–-]", w)]
    found, i = [], 0
    while i < len(toks):
        w, t, wi = toks[i]
        book, j = None, i + 1

        num_prefix = None
        if w in ordinals:
            num_prefix = ordinals[w]
        elif w.isdigit() and 1 <= int(w) <= 5:
            num_prefix = int(w)
        if num_prefix is not None and j < len(toks) and toks[j][0] in numbered:
            book = f"{num_prefix}. {numbered[toks[j][0]]}" if lang_config.get("language_code", "de") == "de" else f"{num_prefix} {numbered[toks[j][0]]}"
            j += 1

        if book is None and w in single:
            book = single[w]

        if book:
            ref_parts = [book]
            chapter, j2 = _parse_spoken_number(toks, j, units, tens)
            if chapter is not None:
                ref_parts.append(str(chapter))
                j = j2
                if j < len(toks) and toks[j][0] in (",", ":"):
                    verse, j3 = _parse_spoken_number(toks, j + 1, units, tens)
                    if verse is not None:
                        ref_parts[-1] = f"{ref_parts[-1]}, {verse}"
                        j = j3
            full_ref = " ".join(ref_parts)
            text = " ".join(x for _, x in words[max(wi, 0):wi + 28])
            if not (found and found[-1]["ref"] == full_ref and t - found[-1]["t"] < 90):
                found.append({"t": round(max(t - 1, 0), 1), "ref": full_ref, "text": text})
            i = max(j, i + 1)
        else:
            i += 1

    if custom_tags:
        tags = [tag.strip().lower() for tag in custom_tags.split(",") if tag.strip()]
        for wi, (t, w) in enumerate(words):
            w_lower = w.lower().strip(".,!?:;„“\"'")
            if w_lower in tags:
                ref_label = f"Tag: {w.strip('.,!?:;„“\"\'').capitalize()}"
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
