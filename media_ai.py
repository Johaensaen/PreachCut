import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.request import Request, urlopen

HIGHLIGHT_MODEL = "qwen2-1_5b-instruct-q4_0.gguf"
HIGHLIGHT_MODEL_URL = "https://huggingface.co/Qwen/Qwen2-1.5B-Instruct-GGUF/resolve/main/qwen2-1_5b-instruct-q4_0.gguf"
HIGHLIGHT_MODEL_SIZE = 937532800
HIGHLIGHT_MODEL_MD5 = "a8c5a783105f87a481543d4ed7d7586d"
FACE_MODEL = "face_detection_yunet_2023mar.onnx"
FACE_MODEL_URL = "https://github.com/opencv/opencv_zoo/raw/refs/heads/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
STYLE_TITLES = {
    "teaching": "Lehre & Bibelbezug",
    "key_message": "Kernaussage",
    "emotional": "Emotionaler Moment (Textvorschlag)"
}
# Qwen2 on German sermon text is roughly 2–3 characters per token. The reply
# and the instruction have to fit in the same window, otherwise llama.cpp
# discards the prompt (n_keep = 0) and the highlight JSON comes from a fragment.
HIGHLIGHT_N_CTX = 4096
HIGHLIGHT_MAX_TOKENS = 400
TRANSCRIPT_MAX_CHARS = 4500

def _file_md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def _download(url, target, progress, expected_size=None, expected_md5=None):
    target = Path(target)
    temporary = target.with_suffix(target.suffix + ".part")
    offset = temporary.stat().st_size if temporary.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    request = Request(url, headers=headers)
    with urlopen(request, timeout=30) as response:
        append = offset > 0 and response.status == 206
        if offset and not append:
            offset = 0
        total = expected_size or (int(response.headers.get("Content-Length", 0)) + offset)
        digest = hashlib.md5()
        if append:
            with open(temporary, "rb") as existing:
                for chunk in iter(lambda: existing.read(1024 * 1024), b""):
                    digest.update(chunk)
        written = offset
        with open(temporary, "ab" if append else "wb") as destination:
            while chunk := response.read(1024 * 1024):
                destination.write(chunk)
                digest.update(chunk)
                written += len(chunk)
                if progress:
                    progress(f"Lade {target.name} herunter...", written, total)
    if expected_size and written != expected_size:
        raise ValueError(f"Unerwartete Modelldateigröße: {written} statt {expected_size} Bytes")
    if expected_md5 and digest.hexdigest() != expected_md5:
        temporary.unlink(missing_ok=True)
        raise ValueError("Prüfsumme des heruntergeladenen Modells stimmt nicht")
    temporary.replace(target)

def has_highlight_model(model_dir):
    target = Path(model_dir) / HIGHLIGHT_MODEL
    return target.exists() and target.stat().st_size == HIGHLIGHT_MODEL_SIZE

def has_face_model(model_dir):
    target = Path(model_dir) / FACE_MODEL
    return target.exists() and target.stat().st_size >= 50000

def get_models_status(model_dir):
    hl = has_highlight_model(model_dir)
    fm = has_face_model(model_dir)
    return {"highlight_model": hl, "face_model": fm, "all_ready": hl and fm}

def ensure_face_model(model_dir, progress=None, allow_download=True):
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    target = model_dir / FACE_MODEL
    if not has_face_model(model_dir):
        if not allow_download:
            return None
        if progress:
            progress("Lade lokales Sprecher-Erkennungsmodell...", 0, 1)
        _download(FACE_MODEL_URL, target, None)
    return target

def prepare_models(model_dir, progress=None):
    model_dir = Path(model_dir)
    highlight_model = _download_highlight_model(model_dir, progress, allow_download=True)
    face_model = ensure_face_model(model_dir, progress, allow_download=True)
    return highlight_model, face_model

def _download_highlight_model(model_dir, progress, allow_download=True):
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    target = model_dir / HIGHLIGHT_MODEL
    if has_highlight_model(model_dir):
        return target
    if not allow_download:
        return None
    if progress:
        progress("Lade Qwen-Textmodell (ca. 940 MB, einmalig)...", 0, HIGHLIGHT_MODEL_SIZE)
    _download(HIGHLIGHT_MODEL_URL, target, progress, HIGHLIGHT_MODEL_SIZE, HIGHLIGHT_MODEL_MD5)
    return target

# gpt4all probiert beim Laden GPU-Backends (CUDA/Kompute), auch wenn wir
# ausdrücklich device="cpu" anfordern. Auf Rechnern ohne passende
# CUDA-Installation meldet Windows dann z. B.
#   Failed to load llamamodel-mainline-cuda.dll: LoadLibraryExW failed with error 0x7e
# Das ist kein Fehler des Laufs – das Modell läuft danach normal auf der
# CPU weiter. Diese Zeilen werden deshalb weder ins Terminal noch als
# Backend-Hinweis-Popup durchgereicht.
_HARMLESS_NATIVE_PATTERNS = (
    re.compile(r"^Failed to load llamamodel-.*\.dll: LoadLibraryExW failed with error 0x[0-9a-fA-F]+\s*$"),
    re.compile(r"^Failed to load .*kompute.*\.dll: LoadLibraryExW failed with error 0x[0-9a-fA-F]+\s*$", re.IGNORECASE),
)


def clean_native_stderr(text):
    """Bekannte harmlose Backend-Probe-Zeilen aus nativer Ausgabe entfernen."""
    kept = []
    for line in (text or "").splitlines():
        if any(pattern.match(line.strip()) for pattern in _HARMLESS_NATIVE_PATTERNS):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


class _NativeStderr:
    """Capture process stderr, including C/C++ writes from gpt4all, then restore it."""

    def __enter__(self):
        self.text = ""
        self._chunks = []
        self._saved = os.dup(2)
        self._read, self._write = os.pipe()
        os.dup2(self._write, 2)
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()
        return self

    def _drain(self):
        while True:
            try:
                chunk = os.read(self._read, 4096)
            except OSError:
                break
            if not chunk:
                break
            self._chunks.append(chunk)

    def __exit__(self, exc_type, exc, tb):
        os.dup2(self._saved, 2)
        os.close(self._write)
        self._thread.join(timeout=2)
        os.close(self._read)
        self.text = clean_native_stderr(
            b"".join(self._chunks).decode("utf-8", errors="replace"))
        if self.text:
            try:
                os.write(2, (self.text + "\n").encode("utf-8", errors="replace"))
            except OSError:
                pass
        os.close(self._saved)
        return False


def _timestamped_transcript(words, max_chars=TRANSCRIPT_MAX_CHARS):
    lines = []
    chunk, chunk_start, chunk_end = [], 0.0, 0.0
    for word in words:
        text = word.get("word", "").strip()
        if not text:
            continue
        start = float(word.get("start", 0))
        end = float(word.get("end", start))
        if chunk and (start - chunk_start >= 18 or len(chunk) >= 55):
            lines.append(f"[{chunk_start:.0f}-{chunk_end:.0f}] {' '.join(chunk)}")
            chunk = []
        if not chunk:
            chunk_start = start
        chunk.append(text)
        chunk_end = end
    if chunk:
        lines.append(f"[{chunk_start:.0f}-{chunk_end:.0f}] {' '.join(chunk)}")
    if not lines:
        return ""
    stride = max(1, math.ceil(sum(len(line) + 1 for line in lines) / max_chars))
    selected = lines[::stride]
    if selected[-1] != lines[-1]:
        selected.append(lines[-1])
    text = "\n".join(selected)
    if len(text) <= max_chars:
        return text
    marker = "\n...\n"
    head_budget = max(0, (max_chars - len(marker)) // 2)
    tail_budget = max(0, max_chars - len(marker) - head_budget)
    head = text[:head_budget].rsplit("\n", 1)[0] or text[:head_budget]
    tail_slice = text[-tail_budget:] if tail_budget else ""
    tail = tail_slice.split("\n", 1)[-1] if "\n" in tail_slice else tail_slice
    return f"{head}{marker}{tail}"[:max_chars]

def _fallback_candidates(words, refs, duration, language="de"):
    starts = [float(ref.get("t", 0)) for ref in refs[:1]]
    starts.extend([duration * 0.38, duration * 0.68])
    styles = list(STYLE_TITLES)
    en_titles = {
        "teaching": "Teaching & Scripture",
        "key_message": "Key Message",
        "emotional": "Emotional Moment (text-based)"
    }
    candidates = []
    for index, style in enumerate(styles):
        clip_duration = min(45.0, max(1.0, duration))
        start = max(0.0, min(starts[index] if index < len(starts) else duration * (index + 1) / 4, max(0.0, duration - clip_duration)))
        excerpt = " ".join(
            word.get("word", "") for word in words
            if start <= float(word.get("start", 0)) <= start + clip_duration
        )
        candidates.append({
            "style": style,
            "title": en_titles[style] if language == "en" else STYLE_TITLES[style],
            "t": round(start, 1),
            "d": round(clip_duration, 1),
            "quote": excerpt[:360],
            "source": "Time-based fallback" if language == "en" else "Zeitbasierte Vorauswahl"
        })
    return candidates

def suggest_highlights(words, refs, duration, model_dir, progress=None, language="de", allow_download=False, runtime_notes=None):
    lang = "en" if str(language or "de").lower().startswith("en") else "de"
    fallback = _fallback_candidates(words, refs, duration, language=lang)
    transcript = _timestamped_transcript(words)
    if not transcript:
        return fallback
    notes = runtime_notes if runtime_notes is not None else []
    captured = None
    try:
        model_path = _download_highlight_model(model_dir, progress, allow_download=allow_download)
        if model_path is None:
            if progress:
                msg = (
                    "Local text model not installed yet; using time-based suggestions."
                    if lang == "en"
                    else "Lokales Textmodell noch nicht vorhanden; nutze Zeitvorschläge."
                )
                progress(msg, 0, 1)
            return fallback
        from gpt4all import GPT4All
        with _NativeStderr() as captured:
            model = GPT4All(
                model_name=model_path.name,
                model_path=str(model_path.parent),
                allow_download=False,
                device="cpu",
                n_ctx=HIGHLIGHT_N_CTX,
                n_threads=max(1, min(8, os.cpu_count() or 2))
            )
            if lang == "en":
                model.config["systemPrompt"] = "<|im_start|>system\nYou analyze English sermon transcripts. Never invent quotes.<|im_end|>\n"
                prompt = (
                    "Analyze this English sermon transcript. Pick exactly three distinct, contiguous "
                    "segments of 25 to 55 seconds each: style teaching (explanation/doctrine), key_message "
                    "(concise core takeaway), and emotional (emotionally phrased passage based on text only; "
                    "audio tone is unavailable). Use only existing timestamp ranges. "
                    "Output only a JSON array of objects {style,start_seconds,end_seconds,quote}. "
                    "quote must be a short verbatim quote from the transcript. No invented words.\n\n"
                    f"Timestamped transcript:\n{transcript}"
                )
                progress_msg = "Generating three local highlight suggestions..."
                source_label = "Local text model"
                title_map = {"teaching": "Teaching & Scripture", "key_message": "Key Message", "emotional": "Emotional Moment (text-based)"}
            else:
                model.config["systemPrompt"] = "<|im_start|>system\nDu analysierst deutsche Predigttranskripte. Erfinde keine Zitate.<|im_end|>\n"
                prompt = (
                    "Analysiere dieses deutsche Predigt-Transkript. Wähle genau drei verschiedene, zusammenhängende "
                    "Stellen von jeweils 25 bis 55 Sekunden: style teaching (Erklärung/Lehre), key_message "
                    "(prägnante Kernaussage) und emotional (emotional formulierte Aussage anhand des Textes; "
                    "Audio-Stimmung ist nicht verfügbar). Nutze ausschließlich vorhandene Zeitbereiche. "
                    "Gib nur ein JSON-Array mit Objekten {style,start_seconds,end_seconds,quote} aus. "
                    "quote muss ein kurzes wörtliches Zitat aus dem Transkript sein. Keine erfundenen Worte.\n\n"
                    f"Transkript mit Zeitbereichen:\n{transcript}"
                )
                progress_msg = "Erstelle drei lokale Highlight-Vorschläge..."
                source_label = "Lokales Textmodell"
                title_map = STYLE_TITLES
            model.config["promptTemplate"] = "<|im_start|>user\n{0}<|im_end|>\n<|im_start|>assistant\n{1}<|im_end|>"
            if progress:
                progress(progress_msg, 0, 1)
            try:
                with model.chat_session():
                    response = model.generate(prompt, max_tokens=HIGHLIGHT_MAX_TOKENS, temp=0.1, top_p=0.8)
            finally:
                model.close()
        match = re.search(r"\[.*\]", response, re.DOTALL)
        parsed = json.loads(match.group(0)) if match else []
        valid = {}
        for item in parsed:
            style = item.get("style")
            if style not in STYLE_TITLES or style in valid:
                continue
            start = float(item.get("start_seconds", 0))
            end = float(item.get("end_seconds", start + 45))
            clip_duration = min(55.0, max(25.0, end - start))
            if not math.isfinite(start) or not math.isfinite(clip_duration):
                continue
            clip_duration = min(clip_duration, max(1.0, duration))
            start = max(0.0, min(start, max(0.0, duration - clip_duration)))
            nearby = [word for word in words if abs(float(word.get("start", 0)) - start) <= 3]
            if nearby:
                start = max(0.0, float(min(nearby, key=lambda word: abs(float(word.get("start", 0)) - start))["start"]))
            excerpt = " ".join(
                word.get("word", "") for word in words
                if start <= float(word.get("start", 0)) <= start + clip_duration
            )
            valid[style] = {
                "style": style,
                "title": title_map[style],
                "t": round(start, 1),
                "d": round(min(clip_duration, max(1.0, duration - start)), 1),
                "quote": excerpt[:360],
                "source": source_label
            }
        return [valid.get(style, fallback[index]) for index, style in enumerate(STYLE_TITLES)]
    except Exception as error:
        if isinstance(error, InterruptedError):
            raise
        if progress:
            progress(f"Textmodell nicht verfügbar; nutze Zeitvorschläge ({error})", 0, 1)
        return fallback
    finally:
        text = (getattr(captured, "text", "") or "").strip()
        if text:
            notes.append(text)

def track_speaker_profile(source, ffmpeg, start, duration, face_model, temp_root, fps=1):
    import cv2

    with tempfile.TemporaryDirectory(prefix="crop-", dir=temp_root) as directory:
        pattern = str(Path(directory) / "frame-%04d.jpg")
        subprocess.run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start}", "-t", f"{duration}",
            "-i", str(source), "-vf", f"fps={fps},scale=640:-2", "-q:v", "5", pattern
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        frames = sorted(Path(directory).glob("frame-*.jpg"))
        if not frames:
            return {"centers": [], "face_height_ratio": None}
        detector = cv2.FaceDetectorYN.create(str(face_model), "", (640, 360), 0.55, 0.3, 5000)
        centers = []
        face_heights = []
        previous = None
        for frame_path in frames:
            frame = cv2.imread(str(frame_path))
            if frame is None:
                centers.append(None)
                continue
            height, width = frame.shape[:2]
            detector.setInputSize((width, height))
            _, faces = detector.detect(frame)
            detections = [] if faces is None else list(faces)
            if detections:
                scored = []
                for face in detections:
                    x, y, face_width, face_height = face[:4]
                    center = float(x + face_width / 2) / width
                    area_score = float(face_width * face_height * face[14])
                    scored.append((center, area_score, float(face_height) / height))
                if previous is None:
                    chosen_item = max(scored, key=lambda item: item[1])
                else:
                    nearby = [item for item in scored if abs(item[0] - previous) < 0.28]
                    chosen_item = min(nearby, key=lambda item: abs(item[0] - previous)) if nearby else max(scored, key=lambda item: item[1])
                chosen = chosen_item[0]
                previous = chosen
                centers.append(chosen)
                face_heights.append(chosen_item[2])
            else:
                centers.append(None)
        known = [index for index, center in enumerate(centers) if center is not None]
        if not known:
            return {"centers": [], "face_height_ratio": None}
        for index, center in enumerate(centers):
            if center is None:
                nearest = min(known, key=lambda known_index: abs(known_index - index))
                centers[index] = centers[nearest]
        smoothed = []
        for center in centers:
            bounded = min(0.95, max(0.05, float(center)))
            smoothed.append(bounded if not smoothed else smoothed[-1] * 0.65 + bounded * 0.35)
        median_face = None
        if face_heights:
            ordered = sorted(face_heights)
            median_face = ordered[len(ordered) // 2]
        return {"centers": smoothed, "face_height_ratio": median_face}


def track_speaker_centers(source, ffmpeg, start, duration, face_model, temp_root, fps=1):
    return track_speaker_profile(source, ffmpeg, start, duration, face_model, temp_root, fps=fps)["centers"]


def detect_slide_bounds(source, ffmpeg, start, duration):
    """Helle Folienfläche im Bild finden (linke/rechte Kante als Anteil).

    Versfolien sind große helle Rechtecke. Gesucht wird ein zusammen-
    hängender heller Spaltenbereich am Bildrand. Gibt (links, rechts)
    oder None zurück.
    """
    try:
        import cv2
        import numpy as np
        cap = cv2.VideoCapture(str(source))
        if not cap.isOpened():
            return None
        bounds = []
        for i in range(5):
            t = start + duration * (0.15 + 0.7 * i / 4)
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (320, 180))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            # Folie = große ruhige Fläche: hell ODER gesättigt-einfarbig
            # (z. B. grüne Versfolie), Spalten mehrheitlich so beschaffen.
            slide_px = (gray > 195) | ((hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 60))
            bright_cols = slide_px.mean(axis=0) > 0.55
            # längster zusammenhängender heller Bereich
            best, cur_start = None, None
            for x, val in enumerate(list(bright_cols) + [False]):
                if val and cur_start is None:
                    cur_start = x
                elif not val and cur_start is not None:
                    if best is None or x - cur_start > best[1] - best[0]:
                        best = (cur_start, x)
                    cur_start = None
            if best and (best[1] - best[0]) / 320 > 0.16:
                bounds.append((best[0] / 320, best[1] / 320))
        cap.release()
        if len(bounds) < 2:
            return None
        left = sorted(b[0] for b in bounds)[len(bounds) // 2]
        right = sorted(b[1] for b in bounds)[len(bounds) // 2]
        return left, right
    except Exception:
        return None


def detect_slide_rect(source, ffmpeg, start, duration):
    """Folien-Rechteck (links, oben, rechts, unten als Anteile) oder None."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(source))
        if not cap.isOpened():
            return None
        rects = []
        for i in range(5):
            t = start + duration * (0.15 + 0.7 * i / 4)
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (320, 180))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            slide_px = (gray > 195) | ((hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 60))
            cols = slide_px.mean(axis=0) > 0.35
            rows = slide_px.mean(axis=1) > 0.35
            def span(mask):
                idx = [i for i, v in enumerate(mask) if v]
                return (min(idx), max(idx) + 1) if idx else None
            cs, rs = span(cols), span(rows)
            if cs and rs and (cs[1] - cs[0]) / 320 > 0.16 and (rs[1] - rs[0]) / 180 > 0.16:
                rects.append((cs[0] / 320, rs[0] / 180, cs[1] / 320, rs[1] / 180))
        cap.release()
        if len(rects) < 2:
            return None
        return tuple(sorted(r[i] for r in rects)[len(rects) // 2] for i in range(4))
    except Exception:
        return None


def clamp_centers_to_slide(centers, slide_bounds, crop_frac=0.32):
    """Person nur bis zur Folien-Kante verfolgen: Der 9:16-Ausschnitt
    darf die Folie höchstens als kleinen Randstreifen zeigen."""
    if not centers or not slide_bounds:
        return centers
    left, right = slide_bounds
    median = sorted(centers)[len(centers) // 2]
    overlap = 0.02  # kleines Stück Folie wie ein Gegenstand vor Ort ist okay
    if left > median:  # Folie rechts von der Person
        max_center = left - crop_frac / 2 + overlap
        return [min(c, max_center) for c in centers]
    if right < median:  # Folie links
        min_center = right + crop_frac / 2 - overlap
        return [max(c, min_center) for c in centers]
    return centers


def vertical_crop_filter(centers, width):
    if not centers:
        center_expr = "iw/2"
    else:
        center_expr = f"{centers[-1]:.5f}*iw"
        for index in range(len(centers) - 2, -1, -1):
            start, end = centers[index], centers[index + 1]
            center_expr = f"if(lt(t,{index + 1}),{start:.5f}*iw+({end - start:.5f}*iw)*(t-{index}),{center_expr})"
    crop_width = "min(iw,ih*9/16)"
    crop_x = f"max(0,min(iw-{crop_width},({center_expr})-{crop_width}/2))"
    height = round(width * 16 / 9)
    return f"crop=w='{crop_width}':h=ih:x='{crop_x}':y=0,scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"