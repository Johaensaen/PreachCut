"""Paket 7: Textqualität – Wörterbuch, Korrekturen, Titel-Varianten."""

import json
import re

from .config import OUT, WORK, get_brand, get_settings, load_json_safe, load_session_plan, save_session_plan


def dictionary_words():
    raw = str(get_settings().get("dictionary_words") or "")
    return [w.strip() for w in re.split(r"[,\n;]", raw) if w.strip()]


def whisper_initial_prompt():
    words = dictionary_words()
    brand = get_brand()
    extras = [brand.get("church_name") or ""]
    all_words = list(dict.fromkeys([w for w in words + extras if w and w != "Meine Gemeinde"]))
    if not all_words:
        return None
    return "Predigt mit den Namen und Begriffen: " + ", ".join(all_words) + "."


def session_dir(sid):
    return WORK / re.sub(r"[^\w\-]", "_", sid or "default")


def get_transcript(sid):
    words = load_json_safe(session_dir(sid) / "words.json", [])
    text = " ".join(w.get("word", "") for w in words)
    return {"words": len(words), "text": text}


def apply_corrections(sid, corrections):
    """Korrekturen (falsch -> richtig) auf Transkript, Plan und SRT anwenden."""
    d = session_dir(sid)
    words = load_json_safe(d / "words.json", [])
    changed = 0
    pairs = [(str(c.get("from") or "").strip(), str(c.get("to") or "").strip())
             for c in corrections or [] if str(c.get("from") or "").strip()]
    for wrong, right in pairs:
        for w in words:
            if w.get("word", "").strip(".,!?:;").lower() == wrong.lower():
                suffix = w["word"][len(w["word"].rstrip(".,!?:;")):]
                w["word"] = right + suffix
                changed += 1
    (d / "words.json").write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    plan = load_session_plan(sid)
    plan_text = json.dumps(plan, ensure_ascii=False)
    for wrong, right in pairs:
        plan_text = re.sub(rf"\b{re.escape(wrong)}\b", right, plan_text, flags=re.IGNORECASE)
    plan = json.loads(plan_text)
    save_session_plan(sid, plan)
    # SRT neu erzeugen, wenn vorhanden
    srt = OUT / "Sermon_Untertitel.srt"
    if srt.exists() and words:
        try:
            from .rendering import write_srt_subtitles
            trim = plan.get("trim") or {}
            write_srt_subtitles(d, srt, float(trim.get('start_sec') or 0), 10**9)
        except Exception:
            pass
    # Korrekturen ins Wörterbuch übernehmen, damit Whisper es nächstes Mal kann
    from .config import save_settings
    existing = dictionary_words()
    for _wrong, right in pairs:
        if right and right not in existing:
            existing.append(right)
    save_settings({"dictionary_words": ", ".join(existing)})
    return {"changed_words": changed, "plan": plan}


def title_variants(sid):
    plan = load_session_plan(sid)
    current = ((plan.get("youtube") or {}).get("title") or "").strip()
    refs = [s.get("ref") for s in plan.get("segments") or []
            if s.get("ref") and not str(s["ref"]).startswith("Tag:")]
    ref = refs[0] if refs else ""
    base = current.split("|")[0].strip() or "Predigt"
    topic = re.sub(rf"^{re.escape(ref)}\s*[–—-]\s*", "", base) if ref else base
    brand = get_brand()
    church = brand.get("church_name") or ""
    variants = []
    if current:
        variants.append(current)
    if ref:
        variants.append(f"{ref} – {topic} | Predigt & Impulse")
        if topic.lower() not in ("predigt", ""):
            variants.append(f"Predigt zu {ref}: {topic}")
            variants.append(f"{topic} ({ref})")
        else:
            variants.append(f"{ref} | Predigt der Woche")
    else:
        variants.append(f"{topic} | Predigt & Impulse")
        variants.append(f"Predigt: {topic}")
    if church and church != "Meine Gemeinde":
        variants.append(f"{base} | {church}")
    return list(dict.fromkeys(v for v in variants if v))[:4]
