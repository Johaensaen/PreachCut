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
    MODELS_DIR,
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
    if clean_ref.lower().startswith("tag:"):
        label1, label2 = f"{clean_ref} (Teil 1)", f"{clean_ref} (Teil 2)"
    else:
        label1, label2 = f"{clean_ref}a", f"{clean_ref}b"
    return [
        {"part_label": label1, "start_sec": start_f, "end_sec": mid_sec, "text": part1_txt},
        {"part_label": label2, "start_sec": mid_sec, "end_sec": round(start_f + dur, 1), "text": part2_txt}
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
                j = j2
                verse = None
                if chapter >= 100:
                    # Whisper schreibt gern "Lukas 322" statt "Lukas 3,22"
                    cand_chapter, cand_verse = divmod(chapter, 100)
                    if 1 <= cand_chapter <= 30 and 1 <= cand_verse <= 80:
                        chapter, verse = cand_chapter, cand_verse
                if verse is None and j < len(toks) and toks[j][0] in (",", ":"):
                    verse, j3 = _parse_spoken_number(toks, j + 1, units, tens)
                    if verse is not None:
                        j = j3
                if verse is None and j < len(toks):
                    # "Lukas 3 22" ohne Komma: zweite Zahl ist der Vers
                    cand, j3 = _parse_spoken_number(toks, j, units, tens)
                    if cand is not None and 1 <= cand <= 80:
                        verse, j = cand, j3
                ref_parts.append(str(chapter) if verse is None else f"{chapter}, {verse}")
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


def _score_thumbnail_face(face, frame_w, frame_h):
    """Gesicht fürs Thumbnail bewerten: einladend statt nur scharf.

    YuNet liefert Box + Landmarks (Augen, Nase, Mundwinkel) + Confidence.
    Belohnt: großes, gut sichtbares Gesicht, Kopf oben (Augen-Mund-Abstand
    groß im Verhältnis zur Gesichtshöhe), breiter/hochgezogener Mund
    (Lächeln). Bestraft: Kopf unten (Gesicht wirkt verkürzt, Augen-Mund
    eng), winziges oder angeschnittenes Gesicht. Leichte Seitenansicht
    ist ausdrücklich okay – direkt in die Kamera ist nicht nötig.
    """
    x, y, w, h = [float(v) for v in face[:4]]
    if w < 30 or h < 30:
        return -1.0
    conf = float(face[14]) if len(face) > 14 else 0.5
    eye_r, eye_l = face[4:6], face[6:8]
    nose = face[8:10]
    mouth_r, mouth_l = face[10:12], face[12:14]
    eye_y = (float(eye_r[1]) + float(eye_l[1])) / 2
    mouth_y = (float(mouth_r[1]) + float(mouth_l[1])) / 2
    mouth_w = abs(float(mouth_l[0]) - float(mouth_r[0]))
    # Kopf oben: Augen-Mund-Strecke ist ein großer Teil der Gesichtshöhe.
    # Schaut die Person nach unten, verkürzt sich diese Strecke deutlich.
    head_up = (mouth_y - eye_y) / max(1.0, h)
    # Lächeln: breiter Mund, Mundwinkel eher oben (nahe an der Nase).
    smile_w = mouth_w / max(1.0, w)
    corner_lift = (float(nose[1]) - mouth_y) / max(1.0, h)
    size_score = min(1.0, (w * h) / max(1.0, frame_w * frame_h) * 14)
    # Gesicht darf nicht am Rand kleben/angeschnitten sein
    cx, cy = (x + w / 2) / frame_w, (y + h / 2) / frame_h
    edge = 1.0 - min(0.6, abs(cx - 0.5) + abs(cy - 0.42))
    score = (
        conf * 30
        + size_score * 18
        + max(0.0, min(1.0, (head_up - 0.30) / 0.28)) * 38
        + max(0.0, min(1.0, (smile_w - 0.30) / 0.35)) * 22
        + max(0.0, min(1.0, (corner_lift + 0.28) / 0.30)) * 8
        + edge * 8
    )
    return score


def extract_best_thumbnail(video_path, output_image_path, job=None, moments_dir=None):
    """Einladenden Sprecher-Ausschnitt fürs Thumbnail finden.

    Früher gewann fast nur die Schärfe – so landete gern ein Moment im
    Thumbnail, in dem die Person nach unten schaut. Jetzt werden viele
    Stellen geprüft und Gesichtsausdruck/Kopfhaltung bewertet; gespeichert
    wird ein Ausschnitt um die Person (Kopf + Schultern), kein Vollbild.
    """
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
        detector = None
        try:
            import media_ai
            model = media_ai.ensure_face_model(MODELS_DIR, allow_download=False)
            if model and Path(model).exists():
                detector = cv2.FaceDetectorYN.create(str(model), "", (640, 360), 0.5, 0.3, 5000)
        except Exception:
            detector = None
        face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        start_f, end_f = int(total_frames * 0.05), int(total_frames * 0.95)
        # Viele Kandidaten: Der einladende Moment ist selten der erste.
        step = max(1, (end_f - start_f) // 220)
        best_score, best_frame, best_face, fallback_frame = -1.0, None, None, None
        moment_candidates = []  # (score, frame_no, frame, face) für Auswahl
        scale = 640.0 / width
        small_h = max(1, int(height * scale))
        for idx, frame_no in enumerate(range(start_f, end_f, step)):
            if job and job.get("state") == "cancelled":
                cap.release()
                return False
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            if fallback_frame is None and idx == 30:
                fallback_frame = frame.copy()
            small = cv2.resize(frame, (640, small_h))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharpness = min(20.0, math.log1p(cv2.Laplacian(gray, cv2.CV_64F).var()))
            brightness = float(gray.mean())
            light_score = max(0.0, 10.0 - abs(brightness - 125.0) / 14.0)
            face_score, face_box = -1.0, None
            if detector is not None:
                detector.setInputSize((640, small_h))
                _, faces = detector.detect(small)
                for face in (faces if faces is not None else []):
                    sc = _score_thumbnail_face(face, 640, small_h)
                    if sc > face_score:
                        face_score, face_box = sc, [float(v) / scale for v in face[:4]]
            if face_box is None:
                faces = face_cascade.detectMultiScale(gray, 1.15, 5, minSize=(40, 40))
                if len(faces):
                    fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                    face_score = 35.0 + min(20.0, fw * fh / (640 * small_h) * 300)
                    face_box = [fx / scale, fy / scale, fw / scale, fh / scale]
            if face_box is None:
                continue  # ohne sichtbares Gesicht kein Thumbnail-Moment
            # Augen offen? Offene Augen erzeugen Kontrast (dunkle Pupille/
            # Wimpern auf Haut), geschlossene sind eine ruhige Linie.
            eye_score = 0.0
            try:
                fx, fy, fw, fh = [v * scale for v in face_box]
                eye_y0 = int(max(0, fy + fh * 0.28)); eye_y1 = int(min(small_h, fy + fh * 0.48))
                eye_x0 = int(max(0, fx + fw * 0.12)); eye_x1 = int(min(640, fx + fw * 0.88))
                patch = gray[eye_y0:eye_y1, eye_x0:eye_x1]
                if patch.size:
                    eye_score = min(18.0, float(patch.std()) * 0.55)
            except Exception:
                pass
            # Gesicht zu klein oder am Bildrand angeschnitten: kein guter
            # Thumbnail-Moment (sonst sieht man nur Körper ohne Kopf).
            fx0, fy0, fw0, fh0 = face_box
            if fh0 < height * 0.09:
                face_score -= 45.0
            if fy0 < height * 0.04 or fy0 + fh0 > height * 0.92:
                face_score -= 35.0
            if fx0 < width * 0.02 or fx0 + fw0 > width * 0.98:
                face_score -= 20.0
            score = face_score + sharpness + light_score + eye_score
            if moments_dir is not None:
                moment_candidates.append((score, frame_no, frame.copy(), face_box))
                moment_candidates.sort(key=lambda c: -c[0])
                del moment_candidates[14:]
            if score > best_score:
                best_score, best_frame, best_face = score, frame.copy(), face_box
        cap.release()
        chosen = best_frame if best_frame is not None else fallback_frame
        if chosen is None:
            return False
        if best_face is not None:
            # Ausschnitt um die Person: Kopf mit Luft oben, Schultern unten,
            # ungefähr hochformatig für die Thumbnail-Layouts.
            fx, fy, fw, fh = best_face
            cx, cy = fx + fw / 2, fy + fh / 2
            crop_h = min(height, fh * 2.7)
            crop_w = min(width, crop_h * 0.92)
            x0 = int(max(0, min(width - crop_w, cx - crop_w / 2)))
            # Gesicht im oberen Drittel, mit Luft über dem Kopf – nie
            # so beschneiden, dass der Kopf abgeschnitten wird.
            y0 = int(max(0, min(height - crop_h, fy - crop_h * 0.16)))
            if y0 > fy - fh * 0.25:
                y0 = int(max(0, fy - fh * 0.25))
            chosen = chosen[y0:int(y0 + crop_h), x0:int(x0 + crop_w)]
        cv2.imwrite(str(output_image_path), chosen, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        if moments_dir is not None:
            # 4 beste, zeitlich getrennte Momente zur Auswahl in der Review
            picked = []
            for score, frame_no, cand_frame, cand_face in moment_candidates:
                if all(abs(frame_no - pf) > total_frames * 0.06 for pf, _ in picked):
                    picked.append((frame_no, (cand_frame, cand_face)))
                if len(picked) >= 4:
                    break
            names = []
            for i, (_fno, (cand_frame, cand_face)) in enumerate(picked, 1):
                img = cand_frame
                if cand_face is not None:
                    fx, fy, fw, fh = cand_face
                    cx = fx + fw / 2
                    crop_h = min(height, fh * 2.7); crop_w = min(width, crop_h * 0.92)
                    x0 = int(max(0, min(width - crop_w, cx - crop_w / 2)))
                    y0 = int(max(0, min(height - crop_h, fy - crop_h * 0.16)))
                    if y0 > fy - fh * 0.25:
                        y0 = int(max(0, fy - fh * 0.25))
                    img = img[y0:int(y0 + crop_h), x0:int(x0 + crop_w)]
                name = f"Sermon_Thumbnail_Moment_{i}.jpg"
                cv2.imwrite(str(Path(moments_dir) / name), img,
                            [int(cv2.IMWRITE_JPEG_QUALITY), 92])
                names.append(name)
            return names or True
        return True
    except Exception:
        return False


def run_preflight_check(video_path):
    """Aufnahme-Check vor dem Start: Ton, Licht, Gesicht, Format.

    Stichproben statt Vollanalyse, damit es in Sekunden fertig ist.
    Jeder Punkt: status ok/warn/info, verständlicher Text, konkreter Tipp.
    """
    import subprocess
    import tempfile
    from .rendering import get_ffmpeg, probe, probe_video_size
    video_path = Path(video_path)
    checks = []
    duration = probe(video_path)
    width, height = probe_video_size(video_path) or (0, 0)
    if width and height:
        ok = width >= 1280 and height >= 720
        checks.append({"label": "Auflösung", "status": "ok" if ok else "warn",
                       "detail": f"{width}×{height}" + ("" if ok else " – unter HD, auf YouTube wirkt das weich. Kamera wenn möglich auf 1080p stellen.")})
    if duration:
        checks.append({"label": "Dauer", "status": "info",
                       "detail": f"{int(duration // 60)}:{int(duration % 60):02d} Min."})
    ff = get_ffmpeg()
    # Ton: Lautstärke-Stichprobe aus der Mitte
    try:
        start = max(0.0, duration * 0.4)
        r = subprocess.run([ff, "-hide_banner", "-ss", str(start), "-t", "30", "-i", str(video_path),
                            "-vn", "-af", "volumedetect", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=60)
        mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
        peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stderr)
        if mean:
            mv, pv = float(mean.group(1)), float(peak.group(1)) if peak else -99
            if pv > -0.5:
                checks.append({"label": "Ton", "status": "warn",
                               "detail": f"Fast übersteuert (Spitze {pv:.0f} dB). Mikrofon etwas weiter weg oder Pegel senken – Übersteuerung kann PreachCut nicht reparieren."})
            elif mv < -32:
                checks.append({"label": "Ton", "status": "warn",
                               "detail": f"Sehr leise (Mittel {mv:.0f} dB). Mikrofon näher an den Sprecher – lauter machen geht, Rauschen wird dann aber mit lauter."})
            else:
                checks.append({"label": "Ton", "status": "ok",
                               "detail": f"Guter Pegel (Mittel {mv:.0f} dB, Spitze {pv:.0f} dB)."})
        else:
            checks.append({"label": "Ton", "status": "warn", "detail": "Keine Tonspur gefunden oder stumm."})
    except Exception:
        checks.append({"label": "Ton", "status": "info", "detail": "Ton konnte nicht geprüft werden."})
    # Bild: Helligkeit + Gesicht aus Stichproben
    try:
        from PIL import Image
        brightness_values, face_hits, frames_seen = [], 0, 0
        detector = None
        try:
            import cv2
            import media_ai
            model = media_ai.ensure_face_model(MODELS_DIR, allow_download=False)
            if model and Path(model).exists():
                detector = cv2.FaceDetectorYN.create(str(model), "", (640, 360), 0.5, 0.3, 5000)
        except Exception:
            detector = None
        with tempfile.TemporaryDirectory() as tmp:
            for i, frac in enumerate((0.15, 0.35, 0.55, 0.75)):
                frame_path = Path(tmp) / f"f{i}.jpg"
                subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                                "-ss", str(max(0.0, duration * frac)), "-i", str(video_path),
                                "-frames:v", "1", "-vf", "scale=640:-2", str(frame_path)],
                               capture_output=True, timeout=30)
                if not frame_path.exists():
                    continue
                frames_seen += 1
                img = Image.open(frame_path).convert("L")
                px = list(img.resize((80, 45)).getdata())
                brightness_values.append(sum(px) / len(px))
                if detector is not None:
                    import cv2
                    frame = cv2.imread(str(frame_path))
                    fh, fw = frame.shape[:2]
                    detector.setInputSize((fw, fh))
                    _, faces = detector.detect(frame)
                    if faces is not None and len(faces):
                        face_hits += 1
        if brightness_values:
            avg = sum(brightness_values) / len(brightness_values)
            if avg < 55:
                checks.append({"label": "Licht", "status": "warn",
                               "detail": "Bild wirkt dunkel. Licht von vorne aufs Gesicht (Fenster/Softbox vor statt hinter dem Sprecher) hilft am meisten."})
            elif avg > 205:
                checks.append({"label": "Licht", "status": "warn",
                               "detail": "Bild wirkt sehr hell/ausgebrannt. Gegenlicht vermeiden, Belichtung etwas senken."})
            else:
                checks.append({"label": "Licht", "status": "ok", "detail": "Helligkeit in Ordnung."})
        if detector is not None and frames_seen:
            if face_hits >= max(1, frames_seen - 1):
                checks.append({"label": "Gesicht", "status": "ok",
                               "detail": "Sprecher ist in den Stichproben gut zu sehen."})
            elif face_hits:
                checks.append({"label": "Gesicht", "status": "warn",
                               "detail": "Gesicht nur in einem Teil der Stichproben gefunden – Kameraausschnitt/Position prüfen, sonst leiden Shorts und Thumbnail."})
            else:
                checks.append({"label": "Gesicht", "status": "warn",
                               "detail": "Kein Gesicht gefunden. Sprecher näher an die Kamera / besser ins Bild setzen."})
    except Exception:
        checks.append({"label": "Bild", "status": "info", "detail": "Bild konnte nicht geprüft werden."})
    checks.append({"label": "Checkliste", "status": "info",
                   "detail": "Mikrofon nah am Sprecher · Licht von vorne · Kamera auf Augenhöhe · ruhiger Hintergrund · Handy lautlos."})
    return checks
