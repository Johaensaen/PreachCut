"""YouTube metadata drafting (clean title filtering) and YouTube Data API v3 upload."""

import re

from .config import YT_CLIENT_SECRET, YT_SCOPES, YT_TOKEN_FILE, get_brand


def derive_topic_from_segments(segments, fallback_prompt="", church_name="Predigt", custom_tags=""):
    excluded = {"merksatz", "punkt", "gedanke", "tag"}
    for tag in (custom_tags or "").split(","):
        cleaned = re.sub(r"[^\w]", "", tag.strip().lower())
        if cleaned:
            excluded.add(cleaned)
    refs, snippets = [], []
    for seg in (segments or [])[:8]:
        ref = (seg.get("ref") or "").strip()
        if ref and not ref.lower().startswith("tag:") and ref not in refs:
            refs.append(ref)
        txt = " ".join((seg.get("text") or "").split())
        if txt:
            snippets.append(txt)
    if refs:
        # "Lukas" + "Lukas 2, 1" nicht doppelt: reine Buchnamen weg,
        # wenn eine genauere Stelle desselben Buchs vorhanden ist.
        refs = [r for r in refs if not any(
            other != r and len(other) > len(r) and other.lower().startswith(r.lower())
            and other[len(r):len(r) + 1] in (" ", ",") for other in refs)]
        return f"{', '.join(refs[:2])} – Predigt"
    if snippets:
        words = [
            w for w in snippets[0].split()
            if re.sub(r"[^\w]", "", w.lower()) not in excluded and not w.lower().startswith("tag:")
        ][:7]
        if words:
            return " ".join(words)
    return church_name


def build_youtube_assist(p):
    title_seed = (p.get("title") or "").strip()
    prompt = (p.get("prompt") or "").strip()
    custom_note = (p.get("custom_addition") or "").strip()
    ui_lang = p.get("ui_lang", "de")
    brand = get_brand()
    base_topic = title_seed or ("Predigt & Impulse" if ui_lang == "de" else "Sermon & Takeaways")
    suggestions = [
        f"{base_topic} | Predigt & Impulse",
        f"Warum {base_topic} heute zählt",
        f"{base_topic} – Klarer Glaube im Alltag"
    ] if ui_lang != "en" else [
        f"{base_topic} | Sermon & Key Takeaways",
        f"Why {base_topic} Matters Today",
        f"{base_topic} – Practical Faith for Everyday Life"
    ]
    desc_parts = [prompt] if prompt else [f"Predigt zum Thema {base_topic}." if ui_lang != "en" else f"Sermon about {base_topic}."]
    if custom_note:
        desc_parts.append(custom_note)
    links = [x for x in (brand.get("website_url"), brand.get("instagram_url"), brand.get("youtube_url")) if x]
    if links:
        desc_parts.append("\n".join(links))
    return {"ok": True, "title_suggestions": suggestions[:3], "description": "\n\n".join(desc_parts)}

def _chapter_timestamp(seconds):
    seconds = max(0, int(round(seconds)))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def build_chapters(segments, trim_start=0.0, ui_lang="de", time_offset=0.0):
    """YouTube-Kapitelmarken aus den erkannten Bibelstellen bauen.

    YouTube verlangt: erste Marke bei 00:00, mindestens drei Marken,
    jede mindestens 10 Sekunden lang. Gibt eine Liste
    [{"t": Sekunden relativ zum Schnitt, "label": str}] zurück oder [],
    wenn zu wenige Stellen erkannt wurden.
    """
    chapters = [{"t": 0.0, "label": "Beginn" if ui_lang != "en" else "Start"}]
    seen = set()
    for seg in segments or []:
        ref = str(seg.get("ref") or "").strip()
        if not ref or ref.lower().startswith("tag:") or ref in seen:
            continue
        t = float(seg.get("t") or 0.0) - float(trim_start or 0.0) + float(time_offset or 0.0)
        if t < 10.0 or t - chapters[-1]["t"] < 10.0:
            continue
        seen.add(ref)
        chapters.append({"t": round(t, 1), "label": ref})
    return chapters if len(chapters) >= 3 else []


def chapters_description_block(chapters, ui_lang="de"):
    if not chapters:
        return ""
    heading = "Kapitel:" if ui_lang != "en" else "Chapters:"
    lines = [heading] + [f"{_chapter_timestamp(c['t'])} {c['label']}" for c in chapters]
    return "\n".join(lines)


def get_youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    creds = Credentials.from_authorized_user_file(str(YT_TOKEN_FILE), YT_SCOPES) if YT_TOKEN_FILE.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(YT_CLIENT_SECRET), YT_SCOPES)
            creds = flow.run_local_server(port=0)
        YT_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)
