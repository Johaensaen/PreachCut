"""Short-Kandidaten passend zum Inhalt auswählen statt zufällig den ersten.

Bisher wurde einfach der erste Kandidat gerendert (erste Bibelstelle,
festes Zeitfenster) – das wirkte oft random und begann/ende mitten im
Satz. Jetzt wird jeder Kandidat an Satzgrenzen angepasst (variable
Länge, Ziel 25–55 s) und nach nachvollziehbaren Kriterien bewertet:
Quelle (Kernaussage/Bibelstelle), Hook am Anfang, vollständige Sätze,
passende Länge und Sprechdichte. Die Begründung steht im Plan und in
der Review, damit die Auswahl nicht wie Magie wirkt.
"""

import re

HOOK_WORDS = {
    "warum", "wieso", "stell", "vorstell", "bedeutet", "wichtig",
    "entscheidend", "nie", "immer", "jeder", "niemand", "angst",
    "hoffnung", "gnade", "liebe", "frei", "freiheit", "vergebung",
    "glaube", "vertrauen", "mut", "trost", "gebet", "jesus", "gott",
    "leben", "herz", "wahrheit", "versprechen", "geschenk",
}
FILLER_STARTS = {"ähm", "äh", "also", "ja", "und", "so", "genau", "okay", "ok"}
SENTENCE_END = (".", "!", "?", "…")


def _is_sentence_end(word):
    return str(word.get("word") or "").rstrip("\"'”’)]").endswith(SENTENCE_END)


def sentence_starts(words):
    """Startzeiten aller Sätze (nach Satzzeichen oder langer Pause)."""
    starts = []
    for i, w in enumerate(words):
        if i == 0:
            starts.append(float(w["start"]))
        elif _is_sentence_end(words[i - 1]) or float(w["start"]) - float(words[i - 1]["end"]) > 1.2:
            starts.append(float(w["start"]))
    return starts


def snap_to_sentences(start, end, words, total_dur, min_dur=25.0, max_dur=60.0):
    """Start/Ende an Satzgrenzen ziehen und Länge in den Zielbereich bringen."""
    if not words:
        return start, end
    starts = sentence_starts(words)
    ends = [float(w["end"]) for w in words if _is_sentence_end(w)]
    # Start: auf den Satzanfang zurück, der den Kandidaten enthält
    # (höchstens 12 s zurück, sonst lieber zum nächsten Satz vor).
    containing = [s for s in starts if s <= start + 0.3]
    if containing and start - containing[-1] <= 12.0:
        start = max(0.0, containing[-1] - 0.15)
    else:
        following = [s for s in starts if s > start]
        if following and following[0] - start <= 6.0:
            start = max(0.0, following[0] - 0.15)
    # Ende: bis zum nächsten Satzende verlängern (höchstens 15 s).
    following_ends = [e for e in ends if e >= end - 0.3]
    if following_ends and following_ends[0] - end <= 15.0:
        end = following_ends[0] + 0.35
    # Zu kurz: weitere Sätze anhängen, bis min_dur erreicht oder max_dur voll.
    while end - start < min_dur:
        more = [e for e in ends if e > end + 0.5]
        if not more or more[0] + 0.35 - start > max_dur:
            break
        end = more[0] + 0.35
    # Zu lang: auf das letzte Satzende innerhalb von max_dur kürzen.
    if end - start > max_dur:
        inside = [e for e in ends if start + 18.0 <= e <= start + max_dur]
        end = (inside[-1] + 0.35) if inside else start + max_dur
    return round(max(0.0, start), 2), round(min(float(total_dur), end), 2)


def _words_between(words, start, end):
    return [w for w in words if float(w["end"]) > start and float(w["start"]) < end]


def score_candidate(cand, words):
    """Punkte + lesbare Gründe für einen Kandidaten."""
    start, end = float(cand["start_sec"]), float(cand["end_sec"])
    duration = max(1.0, end - start)
    inside = _words_between(words, start, end)
    label = str(cand.get("label") or "")
    source = str(cand.get("source") or "")
    score, reasons = 0, []

    if "Kernaussage" in label or "key_message" in str(cand.get("id") or ""):
        score += 30
        reasons.append("Kernaussage der Predigt")
    elif "Emotional" in label or "emotional" in str(cand.get("id") or ""):
        score += 22
        reasons.append("emotionaler Moment")
    elif "Lehre" in label or "teaching" in str(cand.get("id") or ""):
        score += 18
        reasons.append("Lehre mit Bibelbezug")
    elif "Bibelstelle" in source:
        score += 20
        reasons.append("Bibelstelle im Mittelpunkt")
    else:
        score += 6

    if inside:
        first_words = [re.sub(r"[^\wäöüß]", "", w["word"].lower()) for w in inside[:14]]
        hook_hits = [w for w in first_words if w in HOOK_WORDS]
        if any("?" in w["word"] for w in inside[:20]):
            score += 12
            reasons.append("beginnt mit einer Frage")
        elif hook_hits:
            score += min(12, 4 + 3 * len(set(hook_hits)))
            reasons.append("starker Einstieg")
        if first_words and first_words[0] in FILLER_STARTS:
            score -= 8
            reasons.append("beginnt mit Füllwort")
        # Vollständige Sätze am Anfang/Ende?
        starts = sentence_starts(words)
        if any(abs(s - (start + 0.15)) < 1.0 for s in starts):
            score += 12
            reasons.append("beginnt am Satzanfang")
        if _is_sentence_end(inside[-1]):
            score += 12
            reasons.append("endet mit vollständigem Satz")
        # Sprechdichte: zu viele Pausen wirken zäh, zu dicht gehetzt.
        density = len(inside) / duration
        if 1.7 <= density <= 3.2:
            score += 8
        elif density < 1.1:
            score -= 10
            reasons.append("viele Pausen")
    if 32 <= duration <= 48:
        score += 15
        reasons.append(f"ideale Länge ({duration:.0f} s)")
    elif 25 <= duration <= 55:
        score += 8
        reasons.append(f"passende Länge ({duration:.0f} s)")
    elif duration < 18:
        score -= 15
        reasons.append("sehr kurz")
    elif duration > 60:
        score -= 10
        reasons.append("eher lang für einen Short")
    return score, reasons


def rank_short_candidates(candidates, words, total_dur):
    """Kandidaten an Satzgrenzen anpassen, bewerten und sortieren.

    Der beste Kandidat wird als ausgewählt markiert. Die Reihenfolge in
    der Review entspricht danach der Empfehlung, nicht der Fundreihenfolge.
    """
    ranked = []
    for cand in candidates or []:
        item = dict(cand)
        start = float(item.get("start_sec") or 0.0)
        end = float(item.get("end_sec") or start + 40.0)
        start, end = snap_to_sentences(start, end, words, total_dur)
        item["start_sec"], item["end_sec"] = start, end
        item["duration_sec"] = round(end - start, 1)
        item["score"], item["score_reasons"] = score_candidate(item, words)
        item["selected"] = False
        ranked.append(item)
    ranked.sort(key=lambda c: c["score"], reverse=True)
    if ranked:
        ranked[0]["selected"] = True
    return ranked


def pick_distinct_shorts(ranked, count=3, max_overlap=0.45):
    """Die besten Kandidaten ohne starke inhaltliche Überschneidung."""
    picked = []
    for cand in ranked or []:
        start, end = float(cand["start_sec"]), float(cand["end_sec"])
        overlap = False
        for other in picked:
            inter = max(0.0, min(end, float(other["end_sec"])) - max(start, float(other["start_sec"])))
            shorter = min(end - start, float(other["end_sec"]) - float(other["start_sec"]))
            if shorter > 0 and inter / shorter > max_overlap:
                overlap = True
                break
        if not overlap:
            picked.append(cand)
        if len(picked) >= max(1, int(count)):
            break
    return picked
