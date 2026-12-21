"""Paket 10: Sprecher-Profile + Review-PIN (alles lokal in config/)."""
import hashlib
import json
import re
import secrets

from .config import BRAND_DIR, CONFIG_DIR, get_settings, save_settings

TEAM_FILE = CONFIG_DIR / "team.local.json"


def _load():
    try:
        return json.loads(TEAM_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"profiles": [], "review_pin_hash": "", "review_pin_salt": ""}


def _save(data):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    TEAM_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def team_status():
    data = _load()
    return {"profiles": data.get("profiles", []),
            "pin_set": bool(data.get("review_pin_hash"))}


def add_profile(name, dictionary="", tags=None):
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("Name fehlt.")
    data = _load()
    profiles = [p for p in data.get("profiles", []) if p.get("name") != name]
    if tags is None:
        tags = get_settings().get("analysis_tags") or []
    profiles.append({"name": name, "dictionary": (dictionary or "").strip()[:500],
                     "tags": [str(t).strip()[:40] for t in tags if str(t).strip()][:20]})
    data["profiles"] = profiles
    _save(data)
    return team_status()


def delete_profile(name):
    data = _load()
    data["profiles"] = [p for p in data.get("profiles", []) if p.get("name") != name]
    _save(data)
    return team_status()


def apply_profile(name):
    """Profil aktivieren: Sprechername + eigene Wörter ins Wörterbuch."""
    data = _load()
    profile = next((p for p in data.get("profiles", []) if p.get("name") == name), None)
    if not profile:
        raise ValueError("Profil nicht gefunden.")
    settings = get_settings()
    words = [w.strip() for w in re.split(r"[,;\n]", settings.get("dictionary_words", "")) if w.strip()]
    for w in re.split(r"[,;\n]", profile.get("dictionary", "")):
        w = w.strip()
        if w and w not in words:
            words.append(w)
    if profile["name"] not in words:
        words.append(profile["name"])
    update = {"speaker_name": profile["name"],
              "dictionary_words": ", ".join(words)}
    if profile.get("tags"):
        update["analysis_tags"] = profile["tags"]
    save_settings(update)
    return {"ok": True, "speaker_name": profile["name"],
            "analysis_tags": profile.get("tags") or []}


def set_review_pin(pin):
    pin = (pin or "").strip()
    data = _load()
    if not pin:
        data["review_pin_hash"] = ""
        data["review_pin_salt"] = ""
    else:
        if not (4 <= len(pin) <= 12 and pin.isdigit()):
            raise ValueError("PIN muss 4–12 Ziffern haben.")
        salt = secrets.token_hex(8)
        data["review_pin_salt"] = salt
        data["review_pin_hash"] = hashlib.sha256((salt + pin).encode()).hexdigest()
    _save(data)
    return team_status()


def check_review_pin(pin):
    data = _load()
    if not data.get("review_pin_hash"):
        return True
    digest = hashlib.sha256((data.get("review_pin_salt", "") + (pin or "")).encode()).hexdigest()
    return secrets.compare_digest(digest, data["review_pin_hash"])


def set_profile_photo(name, data_url):
    """Backup-Bild pro Profil (brand/profiles/, lokal/ignoriert)."""
    import base64
    data = _load()
    profile = next((p for p in data.get("profiles", []) if p.get("name") == name), None)
    if not profile:
        raise ValueError("Profil nicht gefunden.")
    if "," not in (data_url or ""):
        raise ValueError("Kein Bild erhalten.")
    raw = base64.b64decode(data_url.split(",", 1)[1])
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Bild zu groß (max. 8 MB).")
    folder = BRAND_DIR / "profiles"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w]+", "_", name).strip("_").lower() or "profil"
    target = folder / f"{slug}.jpg"
    target.write_bytes(raw)
    profile["photo_file"] = f"brand/profiles/{slug}.jpg"
    _save(data)
    return team_status()


def active_profile_photo():
    """Backup-Bild des aktiven Sprechers (speaker_name), falls hinterlegt."""
    from .config import BASE
    name = get_settings().get("speaker_name") or ""
    for profile in _load().get("profiles", []):
        if profile.get("name") == name and profile.get("photo_file"):
            path = BASE / profile["photo_file"]
            if path.exists():
                return path
    return None


def detect_speaker(sid):
    """Person im Video erkennen und mit Profil-Backup-Bildern vergleichen.

    Ehrlich heuristisch: Farb-/Struktur-Histogramm des Gesichts-Ausschnitts
    gegen die hinterlegten Profilbilder. Reicht als Vorschlag („Ist das
    Maria?“), die Entscheidung trifft immer der Nutzer im Dialog.
    """
    from .config import BASE, OUT, WORK
    session = WORK / sid
    videos = list(session.glob("video.*"))
    if not videos:
        return {"ok": False, "error": "Kein Video in der Sitzung."}
    OUT.mkdir(parents=True, exist_ok=True)
    face_path = OUT / "speaker_face.jpg"
    found = _quick_face_crop(videos[0], face_path)
    profiles = _load().get("profiles", [])
    matches = []
    if found and face_path.exists():
        try:
            import cv2
            import numpy as np
            def hist(path):
                img = cv2.imread(str(path))
                if img is None:
                    return None
                img = cv2.resize(img, (128, 128))
                h = cv2.calcHist([img], [0, 1, 2], None, [16, 16, 16],
                                 [0, 256, 0, 256, 0, 256])
                cv2.normalize(h, h)
                return h
            face_hist = hist(face_path)
            for profile in profiles:
                score = 0.0
                if profile.get("photo_file"):
                    photo_hist = hist(BASE / profile["photo_file"])
                    if face_hist is not None and photo_hist is not None:
                        score = float(cv2.compareHist(face_hist, photo_hist,
                                                      cv2.HISTCMP_CORREL))
                matches.append({"name": profile.get("name"),
                                "score": round(max(0.0, score), 3),
                                "has_photo": bool(profile.get("photo_file"))})
            matches.sort(key=lambda m: -m["score"])
        except Exception:
            matches = [{"name": p.get("name"), "score": 0, "has_photo": bool(p.get("photo_file"))}
                       for p in profiles]
    else:
        matches = [{"name": p.get("name"), "score": 0, "has_photo": bool(p.get("photo_file"))}
                   for p in profiles]
    return {"ok": True, "face_found": bool(found),
            "face_file": face_path.name if found else None,
            "matches": matches,
            "active_speaker": get_settings().get("speaker_name") or ""}


def create_profile_from_face(sid, name):
    """Neues Profil anlegen und erkanntes Gesicht als Backup-Bild speichern."""
    from .config import OUT
    result = add_profile(name)
    face_path = OUT / "speaker_face.jpg"
    if face_path.exists():
        import base64
        data_url = "data:image/jpeg;base64," + base64.b64encode(face_path.read_bytes()).decode()
        result = set_profile_photo(name, data_url)
    apply_profile(name)
    return result


def _quick_face_crop(video_path, out_path):
    """Schneller Gesichts-Ausschnitt: wenige Stichproben, Sekunden statt Minuten."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total <= 0:
            cap.release()
            return False
        cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        best = None
        for frac in (0.2, 0.35, 0.5, 0.65, 0.8):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * frac))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (640, int(640 * frame.shape[0] / frame.shape[1])))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = cascade.detectMultiScale(gray, 1.1, 5, minSize=(40, 40))
            for (x, y, w, h) in faces:
                if best is None or w * h > best[0]:
                    scale = frame.shape[1] / 640
                    best = (w * h, frame, int(x * scale), int(y * scale),
                            int(w * scale), int(h * scale))
        cap.release()
        if best is None:
            return False
        _, frame, x, y, w, h = best
        pad_x, pad_top, pad_bot = int(w * 0.9), int(h * 0.7), int(h * 1.4)
        x0, y0 = max(0, x - pad_x), max(0, y - pad_top)
        x1 = min(frame.shape[1], x + w + pad_x)
        y1 = min(frame.shape[0], y + h + pad_bot)
        crop = frame[y0:y1, x0:x1]
        if crop.size == 0:
            return False
        return bool(cv2.imwrite(str(out_path), crop))
    except Exception:
        return False
