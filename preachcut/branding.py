"""Branding-Assistent: Farben, Name und Logo automatisch erkennen.

Quellen (alle optional, kombinierbar):
- Gemeinde-Webseite: theme-color, CSS-Farben, Logo-Kandidaten, Name,
  Social-Links (Instagram/YouTube werden mit erkannt).
- Instagram-Profil: Profilbild-Farben und Name (sofern öffentlich lesbar).
- Referenzdateien: Flyer als Bild/PDF/DOCX – dominante Farben daraus.

Ergebnis sind drei Vorschläge (erkannt / ruhiger / kräftiger) mit
Vorschau-Bild. Übernommen wird erst nach Klick in der UI; nichts wird
ohne Bestätigung überschrieben.
"""

import colorsys
import html as html_lib
import io
import ipaddress
import re
import shutil
import socket
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

from .config import BASE, BRAND_DIR, OUT, get_brand, save_brand

USER_AGENT = "Mozilla/5.0 (compatible; PreachCut/1.0; +lokales Predigt-Tool)"
MAX_BYTES = 2_500_000
REFERENCES_DIR = BRAND_DIR / "references"
CANDIDATES_DIR = BRAND_DIR / "candidates"


# ---------------------------------------------------------------- Farben

def rgb_to_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(*(max(0, min(255, int(c))) for c in rgb))


def hex_to_rgb(value):
    value = str(value or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        return None
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def _hsv(rgb):
    return colorsys.rgb_to_hsv(*(c / 255 for c in rgb))


def _adjust(rgb, sat_factor=1.0, val_factor=1.0):
    h, s, v = _hsv(rgb)
    s = max(0.0, min(1.0, s * sat_factor))
    v = max(0.05, min(1.0, v * val_factor))
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, v))


def _is_colorful(rgb):
    _, s, v = _hsv(rgb)
    return s >= 0.25 and 0.12 <= v <= 0.98


def _hue_distance(a, b):
    ha, hb = _hsv(a)[0], _hsv(b)[0]
    d = abs(ha - hb)
    return min(d, 1.0 - d)


def palette_from_image(img, weight=1.0):
    """Dominante, farbige Farben eines Bildes mit Gewicht.

    Gezählt wird in groben Farbkübeln statt Quantisierung – so bleiben
    Akzentfarben (z. B. Gelb im Logo) erhalten statt zu Mischfarben
    zu verschwimmen. Transparente Pixel zählen nicht mit.
    """
    try:
        small = img.convert("RGBA")
        small.thumbnail((180, 180))
        buckets = {}
        for r, g, b, a in small.getdata():
            if a < 128:
                continue
            key = (r // 32, g // 32, b // 32)
            count, sr, sg, sb = buckets.get(key, (0, 0, 0, 0))
            buckets[key] = (count + 1, sr + r, sg + g, sb + b)
    except Exception:
        return []
    total = sum(v[0] for v in buckets.values()) or 1
    result = []
    for count, sr, sg, sb in sorted(buckets.values(), key=lambda v: -v[0])[:30]:
        rgb = (sr // count, sg // count, sb // count)
        if not _is_colorful(rgb):
            continue
        _, s, _ = _hsv(rgb)
        result.append((rgb, (count / total) * (0.4 + s) * weight))
    return result

def merge_palettes(palettes):
    """Ähnliche Farben zusammenfassen, nach Score sortieren."""
    merged = []
    for rgb, score in sorted([c for p in palettes for c in p], key=lambda x: -x[1]):
        for i, (existing, existing_score) in enumerate(merged):
            if _hue_distance(rgb, existing) < 0.04 and \
                    abs(_hsv(rgb)[2] - _hsv(existing)[2]) < 0.25:
                merged[i] = (existing, existing_score + score)
                break
        else:
            merged.append((rgb, score))
    return sorted(merged, key=lambda x: -x[1])


# ---------------------------------------------------------------- Abruf

def _validate_public_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Bitte eine vollständige Web-Adresse angeben (https://…).")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except Exception:
        raise ValueError(f"Adresse nicht erreichbar: {parsed.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Lokale/interne Adressen werden nicht abgerufen.")
    return url


def fetch_url(url, max_bytes=MAX_BYTES):
    _validate_public_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=8) as response:
        final_url = response.geturl()
        _validate_public_url(final_url)
        data = response.read(max_bytes + 1)[:max_bytes]
        content_type = response.headers.get_content_type()
    return data, content_type, final_url


def _meta_content(page, key):
    patterns = [
        rf'<meta[^>]+(?:property|name)=["\']{re.escape(key)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(key)}["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, page, re.I)
        if match:
            return html_lib.unescape(match.group(1)).strip()
    return ""


def _css_colors(text, weight=1.0):
    counts = Counter()
    for match in re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", text):
        rgb = hex_to_rgb(match)
        if rgb and _is_colorful(rgb):
            counts[rgb] += 1
    for r, g, b in re.findall(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", text):
        rgb = (int(r), int(g), int(b))
        if _is_colorful(rgb):
            counts[rgb] += 1
    total = sum(counts.values()) or 1
    return [(rgb, (count / total) * (0.4 + _hsv(rgb)[1]) * weight)
            for rgb, count in counts.most_common(30)]


def _download_image(url):
    from PIL import Image
    data, content_type, _ = fetch_url(url, max_bytes=5_000_000)
    img = Image.open(io.BytesIO(data))
    img.load()
    return img, data, content_type


def analyze_website(url):
    if not re.match(r"https?://", url):
        url = "https://" + url
    data, _, final_url = fetch_url(url)
    page = data.decode("utf-8", errors="ignore")
    result = {"source": "Webseite", "url": final_url, "notes": [], "palettes": []}

    theme = hex_to_rgb(_meta_content(page, "theme-color"))
    if theme and _is_colorful(theme):
        result["palettes"].append([(theme, 1.2)])
        result["notes"].append(f"theme-color {rgb_to_hex(theme)}")
    result["palettes"].append(_css_colors(page, weight=0.8))

    # Verlinkte Stylesheets (max. 3) für die echten Markenfarben
    css_links = re.findall(r'<link[^>]+rel=["\']stylesheet["\'][^>]+href=["\']([^"\']+)["\']', page, re.I)
    css_links += re.findall(r'<link[^>]+href=["\']([^"\']+\.css[^"\']*)["\']', page, re.I)
    for href in list(dict.fromkeys(css_links))[:3]:
        try:
            css_data, _, _ = fetch_url(urllib.parse.urljoin(final_url, href), max_bytes=600_000)
            result["palettes"].append(_css_colors(css_data.decode("utf-8", errors="ignore"), weight=1.0))
        except Exception:
            continue

    # Name: og:site_name ist meist der Gemeindename, sonst Titel kürzen
    name = _meta_content(page, "og:site_name")
    if not name:
        title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        if title:
            name = re.split(r"[|–—-]", html_lib.unescape(title.group(1)).strip())[0].strip()
    result["church_name"] = name[:80]

    # Social-Links mit erkennen
    insta = re.search(r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9_.]+)", page)
    if insta and insta.group(1) not in ("p", "reel", "explore"):
        result["instagram_url"] = f"https://www.instagram.com/{insta.group(1)}/"
    youtube = re.search(r"https?://(?:www\.)?youtube\.com/(?:@|channel/|c/)([A-Za-z0-9_.-]+)", page)
    if youtube:
        result["youtube_url"] = youtube.group(0)

    # Logo-Kandidaten: og:image, apple-touch-icon, img mit "logo" im Pfad
    candidates = []
    og_image = _meta_content(page, "og:image")
    if og_image:
        candidates.append(urllib.parse.urljoin(final_url, og_image))
    for href in re.findall(r'<link[^>]+rel=["\'][^"\']*icon[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', page, re.I):
        candidates.append(urllib.parse.urljoin(final_url, href))
    for src in re.findall(r'<img[^>]+src=["\']([^"\']*logo[^"\']*)["\']', page, re.I):
        candidates.insert(0, urllib.parse.urljoin(final_url, src))
    for candidate in list(dict.fromkeys(candidates))[:4]:
        try:
            img, raw, _ = _download_image(candidate)
            if min(img.size) < 48:
                continue
            result["palettes"].append(palette_from_image(img, weight=1.1))
            CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)
            logo_path = CANDIDATES_DIR / "logo_candidate.png"
            img.convert("RGBA").save(str(logo_path))
            result["logo_candidate"] = str(logo_path.relative_to(BASE))
            result["notes"].append(f"Logo-Kandidat gefunden ({img.size[0]}×{img.size[1]})")
            break
        except Exception:
            continue
    return result


def analyze_instagram(handle_or_url):
    match = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", handle_or_url or "")
    handle = match.group(1) if match else (handle_or_url or "").strip().lstrip("@")
    if not handle:
        raise ValueError("Instagram-Name fehlt.")
    url = f"https://www.instagram.com/{handle}/"
    result = {"source": "Instagram", "url": url, "instagram_url": url,
              "notes": [], "palettes": []}
    data, _, _ = fetch_url(url)
    page = data.decode("utf-8", errors="ignore")
    title = _meta_content(page, "og:title")
    if title:
        name = re.split(r"\(@|•", title)[0].strip()
        if name and "instagram" not in name.lower():
            result["church_name"] = name[:80]
    image_url = _meta_content(page, "og:image")
    if image_url:
        img, _, _ = _download_image(image_url)
        result["palettes"].append(palette_from_image(img, weight=1.0))
        result["notes"].append("Farben aus dem Profilbild")
    else:
        result["notes"].append("Profilbild nicht öffentlich lesbar")
    return result


def analyze_reference_file(path):
    """Flyer & Co.: Bild, PDF (Text + eingebettete Bilder) oder DOCX."""
    from PIL import Image
    path = Path(path)
    result = {"source": f"Referenz {path.name}", "notes": [], "palettes": []}
    suffix = path.suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".webp"):
        img = Image.open(str(path))
        result["palettes"].append(palette_from_image(img, weight=1.3))
        result["notes"].append("Farben aus dem Bild")
    elif suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            result["notes"].append("PDF-Auswertung braucht das Paket pypdf (wird beim Start installiert)")
            return result
        reader = PdfReader(str(path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:4])
        result["palettes"].append(_css_colors(text, weight=0.5))
        images = 0
        for page in reader.pages[:4]:
            for image in getattr(page, "images", [])[:6]:
                try:
                    img = Image.open(io.BytesIO(image.data))
                    result["palettes"].append(palette_from_image(img, weight=1.2))
                    images += 1
                except Exception:
                    continue
        result["notes"].append(f"PDF: {images} eingebettete Bilder ausgewertet")
        insta = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", text)
        if insta:
            result["instagram_url"] = f"https://www.instagram.com/{insta.group(1)}/"
        site = re.search(r"https?://[A-Za-z0-9.-]+\.[a-z]{2,}(?:/[^\s]*)?", text)
        if site and "instagram" not in site.group(0):
            result["website_url"] = site.group(0)
    elif suffix == ".docx":
        images = 0
        with zipfile.ZipFile(str(path)) as archive:
            for name in archive.namelist():
                if name.startswith("word/media/") and images < 8:
                    try:
                        img = Image.open(io.BytesIO(archive.read(name)))
                        result["palettes"].append(palette_from_image(img, weight=1.2))
                        images += 1
                    except Exception:
                        continue
        result["notes"].append(f"DOCX: {images} Bilder ausgewertet")
    else:
        result["notes"].append("Dateityp wird nicht ausgewertet")
    return result


# ---------------------------------------------------------------- Vorschläge

def build_proposals(detected):
    merged = merge_palettes(detected.get("palettes") or [])
    if merged:
        # Markenfarbe statt Hintergrund: gesättigte Farben stark bevorzugen,
        # fast Schwarz/Weiß/Grau (Seitenhintergrund, Schrift) abwerten.
        def brand_score(item):
            rgb, score = item
            _h, sat, val = _hsv(rgb)
            factor = 0.15 + sat * 1.6
            if val < 0.12 or val > 0.96:
                factor *= 0.25
            return score * factor
        merged = sorted(merged, key=brand_score, reverse=True)
        primary = merged[0][0]
        distinct = [(rgb, score) for rgb, score in merged[1:]
                    if _hue_distance(rgb, primary) > 0.12]
        secondary = (max(distinct, key=brand_score)[0]
                     if distinct else _adjust(primary, sat_factor=0.8, val_factor=1.25))
    else:
        brand = get_brand()
        primary = hex_to_rgb(brand["colors"]["primary"]) or (79, 70, 229)
        secondary = hex_to_rgb(brand["colors"]["secondary"]) or (14, 165, 233)

    def scheme(p, s):
        bg = _adjust(p, sat_factor=0.85, val_factor=0.38)
        return {"primary": rgb_to_hex(p), "secondary": rgb_to_hex(s),
                "short_bg": rgb_to_hex(bg), "short_fg": "#F8FAFC"}

    proposals = [
        {"id": "A", "label": "A · Wie erkannt",
         "description": "Farben so, wie sie in den Quellen vorkommen",
         "colors": scheme(primary, secondary)},
        {"id": "B", "label": "B · Ruhiger",
         "description": "Entsättigt und dunkler – wirkt seriös und zeitlos",
         "colors": scheme(_adjust(primary, 0.62, 0.85), _adjust(secondary, 0.62, 0.9))},
        {"id": "C", "label": "C · Kräftiger",
         "description": "Satter und heller – fällt im Feed mehr auf",
         "colors": scheme(_adjust(primary, 1.3, 1.08), _adjust(secondary, 1.3, 1.15))},
    ]
    for proposal in proposals:
        preview = OUT / f"branding_proposal_{proposal['id']}.jpg"
        _render_preview(proposal, detected, preview)
        proposal["preview"] = preview.name
    return proposals


def _render_preview(proposal, detected, out_path):
    """Mini-Titelkarte im Vorschlags-Branding."""
    from PIL import Image, ImageDraw
    from .rendering import load_pillow_font, wrap_text_lines
    colors = proposal["colors"]
    bg = hex_to_rgb(colors["short_bg"])
    primary = hex_to_rgb(colors["primary"])
    secondary = hex_to_rgb(colors["secondary"])
    fg = hex_to_rgb(colors["short_fg"])
    width, height = 960, 540
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width, 8), fill=primary)
    draw.rectangle((0, height - 8, width, height), fill=secondary)
    church = detected.get("church_name") or get_brand().get("church_name") or "Meine Gemeinde"
    logo_rel = detected.get("logo_candidate")
    if logo_rel and (BASE / logo_rel).exists():
        try:
            logo = Image.open(str(BASE / logo_rel)).convert("RGBA")
            logo.thumbnail((220, 110))
            img.paste(logo, ((width - logo.width) // 2, 56), logo)
        except Exception:
            pass
    def centered(text, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) // 2, y), text, fill=fill, font=font)
    centered("PREDIGT", 196, load_pillow_font(24, bold=True), secondary)
    centered("Gottes Liebe für dich", 238, load_pillow_font(52, bold=True), fg)
    centered(church, 322, load_pillow_font(28, bold=True), secondary)
    # Farb-Chips unten
    x = width // 2 - 130
    for key in ("primary", "secondary", "short_bg", "short_fg"):
        draw.rounded_rectangle((x, 430, x + 56, 486), radius=10,
                               fill=hex_to_rgb(colors[key]), outline=(100, 116, 139), width=1)
        x += 68
    OUT.mkdir(parents=True, exist_ok=True)
    img.save(str(out_path), format="JPEG", quality=92)
    return out_path


def detect_branding(website="", instagram="", reference_files=None):
    detected = {"palettes": [], "notes": [], "sources": []}
    errors = []

    def absorb(result):
        detected["palettes"].extend(result.pop("palettes", []))
        detected["notes"].extend(f"{result['source']}: {n}" for n in result.get("notes", []))
        detected["sources"].append(result["source"])
        for key in ("church_name", "website_url", "instagram_url", "youtube_url",
                    "logo_candidate"):
            if result.get(key) and not detected.get(key):
                detected[key] = result[key]

    if website:
        try:
            result = analyze_website(website)
            detected["website_url"] = result["url"]
            absorb(result)
            if not instagram and detected.get("instagram_url"):
                instagram = detected["instagram_url"]
                detected["notes"].append("Instagram-Link auf der Webseite gefunden")
        except Exception as exc:
            errors.append(f"Webseite: {exc}")
    if instagram:
        try:
            absorb(analyze_instagram(instagram))
        except Exception as exc:
            errors.append(f"Instagram: {exc} (Profil evtl. nicht öffentlich lesbar)")
    for name in reference_files or []:
        path = REFERENCES_DIR / Path(name).name
        if path.exists():
            try:
                absorb(analyze_reference_file(path))
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")
    if not detected["sources"]:
        raise ValueError("Keine Quelle konnte ausgewertet werden. " + " ".join(errors))
    detected["errors"] = errors
    detected["proposals"] = build_proposals(detected)
    detected.pop("palettes", None)
    return detected


def apply_branding(proposal, detected):
    brand = get_brand()
    colors = {k: v for k, v in (proposal.get("colors") or {}).items()
              if k in ("primary", "secondary", "short_bg", "short_fg") and hex_to_rgb(v)}
    if colors:
        brand["colors"].update(colors)
    for key in ("church_name", "website_url", "instagram_url", "youtube_url"):
        if detected.get(key):
            brand[key] = detected[key]
    logo_rel = detected.get("logo_candidate")
    if logo_rel and (BASE / logo_rel).exists():
        BRAND_DIR.mkdir(parents=True, exist_ok=True)
        target = BRAND_DIR / "logo.png"
        shutil.copy(str(BASE / logo_rel), str(target))
        brand["logo_file"] = "brand/logo.png"
    return save_brand(brand)


DEFAULT_PRIMARY = "#4F46E5"


def extract_video_colors(video_path):
    """Dominante Markenfarbe aus dem Video (z. B. grüne Versfolien).

    Randbereiche zählen doppelt (Folien-Hintergrund sitzt am Rand,
    in der Mitte ist meist die Person/Haut). Gesättigte Farben gewinnen.
    """
    try:
        import cv2
        from PIL import Image
    except Exception:
        return None
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    palettes = []
    try:
        for i in range(14):
            if total > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (0.05 + 0.9 * i / 13)))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(frame, (160, 90))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            palettes.append(palette_from_image(Image.fromarray(rgb), weight=1.0))
            border = rgb.copy()
            border[18:-18, 32:-32] = 0  # Mitte (Person) ausblenden
            palettes.append(palette_from_image(Image.fromarray(border), weight=2.0))
    finally:
        cap.release()
    merged = merge_palettes(palettes)
    if not merged:
        return None
    def score(item):
        rgb, sc = item
        _h, sat, val = _hsv(rgb)
        factor = 0.15 + sat * 1.8
        if val < 0.10 or val > 0.97:
            factor *= 0.2
        return sc * factor
    merged = sorted(merged, key=score, reverse=True)
    primary = merged[0][0]
    distinct = [(rgb, sc) for rgb, sc in merged[1:] if _hue_distance(rgb, primary) > 0.12]
    secondary = (max(distinct, key=score)[0] if distinct
                 else _adjust(primary, sat_factor=0.8, val_factor=1.3))
    return {
        "primary": rgb_to_hex(primary),
        "secondary": rgb_to_hex(secondary),
        "short_bg": rgb_to_hex(_adjust(primary, sat_factor=0.85, val_factor=0.38)),
        "short_fg": "#F8FAFC",
    }


def apply_video_colors_if_no_branding(video_path):
    """Nur wenn noch kein eigenes Branding hinterlegt ist (Standardfarbe):
    Farbe aus dem Video übernehmen und speichern. Gibt Farben oder None."""
    brand = get_brand()
    current = (brand.get("colors") or {}).get("primary", "")
    if current and current.upper() != DEFAULT_PRIMARY:
        return None
    colors = extract_video_colors(video_path)
    if not colors:
        return None
    brand.setdefault("colors", {}).update(colors)
    brand["colors_source"] = "video"
    save_brand(brand)
    return colors
