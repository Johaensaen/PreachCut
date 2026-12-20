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
    links = [x for x in (brand.get("website_url"), brand.get("instagram_url")) if x]
    if links:
        desc_parts.append("\n".join(links))
    return {"ok": True, "title_suggestions": suggestions[:3], "description": "\n\n".join(desc_parts)}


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
