"""Element-Bibliothek: gelungene Karten und Designs wiederverwenden.

Gespeichert werden erstellte Elemente (Titelkarte, Endcards, Thumbnail,
Branding-Vorschlag) unter brand/library/. Pro Art kann ein Element als
Standard festgelegt werden – dann nutzt das Rendern genau dieses Element
wieder, statt es neu zu erstellen. Ohne Standard wird wie bisher frisch
generiert, sodass man jederzeit Neues ausprobieren kann.
"""

import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from .config import BASE, BRAND_DIR, OUT, WORK, get_brand, load_session_plan, save_brand

LIBRARY_DIR = BRAND_DIR / "library"
INDEX_FILE = LIBRARY_DIR / "library.json"

KINDS = {
    "intro": "Titelkarte",
    "endcard_long": "Endcard Langversion",
    "endcard_short": "Endcard Short",
    "thumbnail": "Thumbnail",
    "branding": "Branding",
}


def _load_index():
    try:
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_index(items):
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def list_elements():
    brand = get_brand()
    active = brand.get("active_elements") or {}
    items = []
    for item in _load_index():
        path = BASE / item.get("file", "")
        if not path.exists():
            continue
        entry = dict(item)
        entry["kind_label"] = KINDS.get(item["kind"], item["kind"])
        entry["active"] = active.get(item["kind"]) == item["id"]
        entry["url"] = f"/library/{item['kind']}/{path.name}"
        items.append(entry)
    return sorted(items, key=lambda x: x.get("created", ""), reverse=True)


def save_element(kind, source_path, name="", meta=None):
    if kind not in KINDS:
        raise ValueError(f"Unbekannte Element-Art: {kind}")
    source_path = Path(source_path)
    if not source_path.exists():
        raise ValueError(f"Datei nicht gefunden: {source_path.name}")
    element_id = f"{kind}_{int(time.time() * 1000)}"
    target_dir = LIBRARY_DIR / kind
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{element_id}{source_path.suffix.lower() or '.jpg'}"
    shutil.copy(str(source_path), str(target))
    brand = get_brand()
    item = {
        "id": element_id,
        "kind": kind,
        "name": name or KINDS[kind],
        "file": str(target.relative_to(BASE)),
        "created": datetime.now().isoformat(timespec="seconds"),
        "colors": dict(brand.get("colors") or {}),
        "church_name": brand.get("church_name") or "",
        "meta": meta or {},
    }
    items = _load_index()
    items.append(item)
    _save_index(items)
    return item


def save_current_elements(sid, selected_thumbnail=""):
    """Die Elemente des aktuellen Laufs in die Bibliothek übernehmen."""
    sid = re.sub(r"[^\w\-]", "_", sid or "default")
    plan = load_session_plan(sid)
    title = ((plan.get("youtube") or {}).get("title") or "").split("|")[0].strip()
    date_label = datetime.now().strftime("%d.%m.%Y")
    session_dir = WORK / sid
    candidates = [
        ("intro", session_dir / "intro_card.jpg", f"Titelkarte {date_label}"),
        ("endcard_long", session_dir / "endcard_long.jpg", f"Endcard Langversion {date_label}"),
        ("endcard_short", session_dir / "endcard_short.jpg", f"Endcard Short {date_label}"),
        ("thumbnail", OUT / Path(selected_thumbnail or "Sermon_Thumbnail_Custom.jpg").name,
         f"Thumbnail {date_label}"),
    ]
    saved, missing = [], []
    for kind, path, name in candidates:
        if path.exists():
            saved.append(save_element(kind, path, name=name,
                                      meta={"sermon_title": title, "session": sid}))
        else:
            missing.append(KINDS[kind])
    if not saved:
        raise ValueError("Keine erstellten Elemente gefunden – erst einen Lauf rendern.")
    return {"saved": saved, "missing": missing}


def save_branding_proposal(proposal, detected):
    preview = OUT / Path(proposal.get("preview") or "").name
    return save_element(
        "branding", preview,
        name=f"Branding {proposal.get('label', '')}".strip(),
        meta={"colors": proposal.get("colors") or {},
              "church_name": (detected or {}).get("church_name") or "",
              "website_url": (detected or {}).get("website_url") or "",
              "instagram_url": (detected or {}).get("instagram_url") or "",
              "logo_candidate": (detected or {}).get("logo_candidate") or ""})


def set_active(kind, element_id):
    """Element als Standard festlegen (oder mit None wieder frisch generieren)."""
    if kind not in KINDS:
        raise ValueError(f"Unbekannte Element-Art: {kind}")
    brand = get_brand()
    active = dict(brand.get("active_elements") or {})
    if element_id:
        item = next((i for i in _load_index()
                     if i["id"] == element_id and i["kind"] == kind), None)
        if not item:
            raise ValueError("Element nicht gefunden.")
        active[kind] = element_id
        if kind == "branding":
            meta = item.get("meta") or {}
            if meta.get("colors"):
                brand.setdefault("colors", {}).update(meta["colors"])
            for key in ("church_name", "website_url", "instagram_url"):
                if meta.get(key):
                    brand[key] = meta[key]
            logo = meta.get("logo_candidate")
            if logo and (BASE / logo).exists():
                target = BRAND_DIR / "logo.png"
                BRAND_DIR.mkdir(parents=True, exist_ok=True)
                shutil.copy(str(BASE / logo), str(target))
                brand["logo_file"] = "brand/logo.png"
    else:
        active.pop(kind, None)
    brand["active_elements"] = active
    save_brand(brand)
    return list_elements()


def delete_element(element_id):
    items = _load_index()
    item = next((i for i in items if i["id"] == element_id), None)
    if not item:
        raise ValueError("Element nicht gefunden.")
    path = BASE / item.get("file", "")
    if path.exists() and LIBRARY_DIR in path.parents:
        path.unlink()
    _save_index([i for i in items if i["id"] != element_id])
    brand = get_brand()
    active = dict(brand.get("active_elements") or {})
    if active.get(item["kind"]) == element_id:
        active.pop(item["kind"], None)
        brand["active_elements"] = active
        save_brand(brand)
    return list_elements()


def active_element_path(kind):
    """Pfad des als Standard festgelegten Elements oder None."""
    active = (get_brand().get("active_elements") or {}).get(kind)
    if not active:
        return None
    item = next((i for i in _load_index()
                 if i["id"] == active and i["kind"] == kind), None)
    if not item:
        return None
    path = BASE / item.get("file", "")
    return path if path.exists() else None


def _contrast(rgb_a, rgb_b):
    def luminance(rgb):
        channels = []
        for value in rgb:
            v = value / 255
            channels.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
    la, lb = luminance(rgb_a), luminance(rgb_b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def element_suggestions():
    """Konkrete Verbesserungsvorschläge zu Branding und gespeicherten Elementen."""
    from .branding import hex_to_rgb
    brand = get_brand()
    colors = brand.get("colors") or {}
    items = list_elements()
    active = brand.get("active_elements") or {}
    suggestions = []

    bg = hex_to_rgb(colors.get("short_bg"))
    fg = hex_to_rgb(colors.get("short_fg"))
    secondary = hex_to_rgb(colors.get("secondary"))
    if bg and fg and _contrast(bg, fg) < 7:
        suggestions.append({
            "title": "Textkontrast erhöhen",
            "detail": f"Schrift auf Karten-Hintergrund hat nur {_contrast(bg, fg):.1f}:1 Kontrast. "
                      "Hellerer Text oder dunklerer Hintergrund wirkt auf dem Handy deutlich klarer."})
    if bg and secondary and _contrast(bg, secondary) < 3:
        suggestions.append({
            "title": "Akzentfarbe heller machen",
            "detail": "Die Akzentfarbe hebt sich kaum vom Hintergrund ab – "
                      "Gemeindename und Bibelstellen könnten schwer lesbar sein."})
    if active.get("intro"):
        item = next((i for i in items if i["id"] == active["intro"]), None)
        title = ((item or {}).get("meta") or {}).get("sermon_title")
        suggestions.append({
            "title": "Titelkarte enthält festen Predigttitel",
            "detail": (f"Die aktive Titelkarte zeigt „{title}“." if title else
                       "Die aktive Titelkarte zeigt einen festen Titel.") +
                      " Für neue Predigten passt sie nur, wenn der Titel gleich bleibt – "
                      "sonst Standard lösen und frisch generieren lassen."})
    for kind in ("intro", "endcard_long", "endcard_short"):
        saved = [i for i in items if i["kind"] == kind]
        if saved and not active.get(kind):
            suggestions.append({
                "title": f"{KINDS[kind]} als Standard festlegen",
                "detail": f"{len(saved)} gespeicherte Variante(n) vorhanden. Als Standard "
                          "festgelegt, sieht jede Predigt gleich aus (Wiedererkennung) "
                          "und das Rendern spart die Neuerstellung."})
    thumb = next((i for i in items if i["kind"] == "thumbnail"), None)
    if thumb and (thumb.get("colors") or {}) != colors:
        suggestions.append({
            "title": "Thumbnail-Farben an aktuelles Branding angleichen",
            "detail": "Das gespeicherte Thumbnail nutzt andere Farben als das aktuelle "
                      "Branding. Einmal neu erstellen und speichern sorgt für ein "
                      "einheitliches Kanalbild."})
    if not items:
        suggestions.append({
            "title": "Erste Elemente speichern",
            "detail": "Nach einem gelungenen Lauf in der Review „Elemente speichern“ "
                      "klicken – dann lassen sich Titelkarte, Endcards und Thumbnail "
                      "als Standard wiederverwenden."})
    if not suggestions:
        suggestions.append({
            "title": "Alles stimmig",
            "detail": "Kontraste passen und die Standards sind gesetzt. "
                      "Neue Varianten kannst du jederzeit generieren und vergleichen."})
    return suggestions
