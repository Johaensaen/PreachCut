"""Veröffentlichung: Instagram, TikTok und Podcast (Spotify & Co.).

Ehrliche Plattform-Realität:
- Instagram: Publishing-API nur für Professional-Konten (Business/Creator).
  Das Video muss unter einer öffentlich erreichbaren URL liegen, Meta lädt
  es von dort. Für das eigene Konto reicht eine eigene Meta-App; für fremde
  Gemeinden braucht es App Review + Business Verification.
- TikTok: Content Posting API. Ohne TikTok-Audit der App sind Posts nur
  privat sichtbar; öffentlich erst nach bestandenem Audit.
- Spotify: Keine Upload-API. Podcasts laufen über einen RSS-Feed, den man
  einmalig bei Spotify for Creators einreicht; neue Folgen erscheinen dann
  automatisch. PreachCut erzeugt MP3 + RSS-Feed dafür.

Tokens liegen lokal in config/social.local.json und werden nie an die
Oberfläche zurückgegeben (nur ob gesetzt).
"""

import json
import re
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .config import BASE, CONFIG_DIR, OUT, ensure_dirs, get_brand, load_json_safe

SOCIAL_FILE = CONFIG_DIR / "social.local.json"
PODCAST_DIR = OUT / "podcast"
EPISODES_FILE = PODCAST_DIR / "episodes.json"

DEFAULT_SOCIAL = {
    "instagram_handle": "",
    "instagram_user_id": "",
    "instagram_access_token": "",
    "tiktok_handle": "",
    "tiktok_access_token": "",
    "podcast_title": "",
    "podcast_author": "",
    "podcast_description": "",
    "podcast_base_url": "",
    "spotify_show_url": "",
}


def get_social():
    data = load_json_safe(SOCIAL_FILE, {})
    return {**DEFAULT_SOCIAL, **(data if isinstance(data, dict) else {})}


def save_social(incoming):
    ensure_dirs()
    current = get_social()
    for key in DEFAULT_SOCIAL:
        if key in (incoming or {}):
            value = str(incoming.get(key) or "").strip()
            # Leeres Token-Feld = vorhandenes Token behalten
            if key.endswith("access_token") and not value:
                continue
            current[key] = value
    SOCIAL_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return social_status()


def social_status():
    social = get_social()
    return {
        "instagram_handle": social["instagram_handle"],
        "instagram_user_id": social["instagram_user_id"],
        "instagram_connected": bool(social["instagram_access_token"] and social["instagram_user_id"]),
        "tiktok_handle": social["tiktok_handle"],
        "tiktok_connected": bool(social["tiktok_access_token"]),
        "podcast_title": social["podcast_title"],
        "podcast_author": social["podcast_author"],
        "podcast_description": social["podcast_description"],
        "podcast_base_url": social["podcast_base_url"],
        "spotify_show_url": social["spotify_show_url"],
    }


def build_caption(plan, platform="instagram"):
    title = (plan.get("youtube") or {}).get("title") or "Predigt"
    title = title.split("|")[0].strip()
    brand = get_brand()
    church = brand.get("church_name") or ""
    refs = [s.get("ref") for s in plan.get("segments") or [] if s.get("ref") and not str(s["ref"]).startswith("Tag:")]
    lines = [title]
    if refs:
        lines.append("📖 " + ", ".join(dict.fromkeys(refs))[:120])
    lines.append("Die ganze Predigt findest du auf unserem YouTube-Kanal" +
                 (f": {brand['youtube_url']}" if brand.get("youtube_url") else "."))
    tags = ["#Predigt", "#Glaube", "#Jesus", "#Kirche", "#Bibel", "#Christlich"]
    if church and church != "Meine Gemeinde":
        tags.append("#" + re.sub(r"[^A-Za-zÄÖÜäöüß0-9]", "", church))
    if platform == "tiktok":
        tags += ["#fyp", "#christiantiktok"]
    lines.append(" ".join(tags))
    return "\n\n".join(lines)[:2200]


def _http_json(url, data=None, headers=None, method=None):
    body = None
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    if data is not None:
        body = json.dumps(data).encode() if hdrs["Content-Type"] == "application/json" else data
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method or ("POST" if body else "GET"))
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")


def publish_instagram_reel(public_video_url, caption):
    social = get_social()
    if not social["instagram_access_token"] or not social["instagram_user_id"]:
        raise ValueError("Instagram ist noch nicht verknüpft (Einstellungen → Veröffentlichung: IG-User-ID + Access Token).")
    if not str(public_video_url).startswith("https://"):
        raise ValueError("Instagram lädt das Video von einer öffentlichen HTTPS-URL – eine lokale Datei reicht nicht. "
                         "Lade den Short z. B. zuerst als YouTube-Short hoch oder stelle ihn öffentlich bereit und füge die URL ein.")
    token = social["instagram_access_token"]
    ig_id = social["instagram_user_id"]
    params = urllib.parse.urlencode({
        "media_type": "REELS", "video_url": public_video_url,
        "caption": caption, "access_token": token,
    }).encode()
    req = urllib.request.Request(f"https://graph.facebook.com/v21.0/{ig_id}/media", data=params)
    with urllib.request.urlopen(req, timeout=60) as resp:
        container = json.loads(resp.read().decode())
    container_id = container.get("id")
    if not container_id:
        raise ValueError(f"Instagram-Container fehlgeschlagen: {container}")
    import time
    for _ in range(30):
        status = _http_json(
            f"https://graph.facebook.com/v21.0/{container_id}?fields=status_code&access_token={urllib.parse.quote(token)}")
        if status.get("status_code") == "FINISHED":
            break
        if status.get("status_code") == "ERROR":
            raise ValueError("Instagram konnte das Video nicht verarbeiten (ERROR).")
        time.sleep(5)
    params = urllib.parse.urlencode({"creation_id": container_id, "access_token": token}).encode()
    req = urllib.request.Request(f"https://graph.facebook.com/v21.0/{ig_id}/media_publish", data=params)
    with urllib.request.urlopen(req, timeout=60) as resp:
        result = json.loads(resp.read().decode())
    return {"platform": "instagram", "id": result.get("id")}


def publish_tiktok_video(video_path, caption, privacy="SELF_ONLY"):
    social = get_social()
    if not social["tiktok_access_token"]:
        raise ValueError("TikTok ist noch nicht verknüpft (Einstellungen → Veröffentlichung: Access Token).")
    video_path = Path(video_path)
    size = video_path.stat().st_size
    chunk = 10 * 1024 * 1024
    init = _http_json(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        data={
            "post_info": {"title": caption[:2200], "privacy_level": privacy,
                          "disable_duet": False, "disable_comment": False, "disable_stitch": False},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": min(chunk, size), "total_chunk_count": (size + chunk - 1) // chunk},
        },
        headers={"Authorization": f"Bearer {social['tiktok_access_token']}"},
    )
    data = init.get("data") or {}
    upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
    if not upload_url:
        raise ValueError(f"TikTok-Upload konnte nicht gestartet werden: {init.get('error') or init}")
    offset = 0
    with video_path.open("rb") as fh:
        while offset < size:
            part = fh.read(chunk)
            req = urllib.request.Request(upload_url, data=part, method="PUT", headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {offset}-{offset + len(part) - 1}/{size}",
            })
            with urllib.request.urlopen(req, timeout=120):
                pass
            offset += len(part)
    return {"platform": "tiktok", "id": publish_id, "privacy": privacy,
            "note": "Ohne TikTok-Audit der App ist der Post nur privat sichtbar." if privacy == "SELF_ONLY" else ""}


def export_podcast_episode(plan, ffmpeg):
    """MP3 aus der Langversion + RSS-Feed aktualisieren (Spotify & Co.)."""
    social = get_social()
    brand = get_brand()
    long_file = OUT / ("Sermon_Longversion_16x9_Vorschau.mp4" if plan.get("preview_render")
                       else "Sermon_Longversion_16x9.mp4")
    if not long_file.exists():
        raise ValueError("Keine Langversion gefunden – bitte erst rendern.")
    PODCAST_DIR.mkdir(parents=True, exist_ok=True)
    title = ((plan.get("youtube") or {}).get("title") or "Predigt").split("|")[0].strip()
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "predigt"
    stamp = datetime.now().strftime("%Y-%m-%d")
    mp3 = PODCAST_DIR / f"{stamp}-{slug}.mp3"
    cmd = [ffmpeg, "-y", "-i", str(long_file), "-vn", "-codec:a", "libmp3lame",
           "-b:a", "128k", "-ar", "44100", "-ac", "2",
           "-metadata", f"title={title}",
           "-metadata", f"artist={social['podcast_author'] or brand.get('church_name') or ''}",
           str(mp3)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if result.returncode != 0 or not mp3.exists():
        raise ValueError("MP3-Export fehlgeschlagen: " + (result.stderr or "")[-400:])
    episodes = load_json_safe(EPISODES_FILE, [])
    episodes = [e for e in episodes if e.get("file") != mp3.name]
    episodes.insert(0, {
        "title": title, "file": mp3.name, "bytes": mp3.stat().st_size,
        "date": datetime.now(timezone.utc).isoformat(),
        "description": (plan.get("youtube") or {}).get("description") or title,
    })
    EPISODES_FILE.write_text(json.dumps(episodes, ensure_ascii=False, indent=2), encoding="utf-8")
    feed = build_podcast_feed(episodes)
    (PODCAST_DIR / "feed.xml").write_text(feed, encoding="utf-8")
    return {"mp3": f"podcast/{mp3.name}", "feed": "podcast/feed.xml", "episodes": len(episodes)}


def build_podcast_feed(episodes):
    social = get_social()
    brand = get_brand()
    title = social["podcast_title"] or f"Predigten – {brand.get('church_name') or 'Meine Gemeinde'}"
    author = social["podcast_author"] or brand.get("church_name") or ""
    base = (social["podcast_base_url"] or "").rstrip("/")
    items = []
    for ep in episodes:
        url = f"{base}/{ep['file']}" if base else ep["file"]
        pub = format_datetime(datetime.fromisoformat(ep["date"]))
        items.append(f"""    <item>
      <title>{xml_escape(ep['title'])}</title>
      <description>{xml_escape(ep.get('description') or '')}</description>
      <pubDate>{pub}</pubDate>
      <enclosure url="{xml_escape(url)}" length="{ep.get('bytes', 0)}" type="audio/mpeg"/>
      <guid isPermaLink="false">{xml_escape(ep['file'])}</guid>
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>{xml_escape(title)}</title>
    <link>{xml_escape(brand.get('website_url') or base)}</link>
    <description>{xml_escape(social['podcast_description'] or title)}</description>
    <language>de-de</language>
    <itunes:author>{xml_escape(author)}</itunes:author>
    <itunes:explicit>false</itunes:explicit>
{chr(10).join(items)}
  </channel>
</rss>
"""
