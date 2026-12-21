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


def add_profile(name, dictionary=""):
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("Name fehlt.")
    data = _load()
    profiles = [p for p in data.get("profiles", []) if p.get("name") != name]
    profiles.append({"name": name, "dictionary": (dictionary or "").strip()[:500]})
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
    save_settings({"speaker_name": profile["name"],
                   "dictionary_words": ", ".join(words)})
    return {"ok": True, "speaker_name": profile["name"]}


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
