"""Background job runners and progress synchronization."""

import json
import shutil
import threading
import time
import traceback
from pathlib import Path

import media_ai

from .analysis import (
    check_whisper_av_compatibility,
    detect_slide_in_video_calibrated,
    extract_best_thumbnail,
    find_overlapping_shorts,
    find_refs,
    split_scripture_for_short,
    update_slide_fingerprints_and_report,
)
from .config import (
    BASE,
    MODELS_DIR,
    OUT,
    WORK,
    get_brand,
    get_msg,
    get_settings,
    load_language_config,
    load_session_plan,
    log_error,
    save_session_plan,
    send_completion_email,
)
from .qc import build_qc_report
from .rendering import (
    apply_long_slide_overlay,
    build_custom_thumbnail,
    build_thumbnail_variants,
    probe,
    render_brand_short_overlay_image,
    INTRO_CARD_DURATION,
    normalize_mp4_container,
    render_long_video,
    render_short_clip,
    write_srt_subtitles,
)
from .shorts import pick_distinct_shorts, rank_short_candidates
from .youtube import (
    build_chapters,
    build_youtube_assist,
    chapters_description_block,
    derive_topic_from_segments,
    get_youtube_service,
)

JOBS = {}
MODEL_SETUP = {"state": "idle", "pct": 0, "msg": "", "all_ready": False}
_MODEL_SETUP_LOCK = threading.Lock()


def _mark_job_error(job, context="Job"):
    if job.get("state") == "cancelled":
        return
    detail = traceback.format_exc().strip()
    last_msg = str(job.get("msg") or "")[:300]
    log_path = log_error(
        f"{context} fehlgeschlagen (Fortschritt: {job.get('pct', '?')}%, letzte Meldung: {last_msg or '-'})",
        detail=detail,
    )
    job.update(state="error", msg=detail, error_log=log_path)


def get_models_status_snapshot():
    status = media_ai.get_models_status(MODELS_DIR)
    with _MODEL_SETUP_LOCK:
        snap = dict(MODEL_SETUP)
    snap.update(status)
    if status["all_ready"] and snap["state"] in ("idle", "downloading"):
        snap.update(state="ready", pct=100, msg="Alle lokalen KI-Modelle sind bereit (Offline-Modus aktiv).")
    return snap


def start_auto_model_setup(print_console=True):
    """Automatically downloads missing local AI models in the background on first launch."""
    settings = get_settings()
    need_hl = bool(settings.get("ai_highlights_enabled", True)) and not media_ai.has_highlight_model(MODELS_DIR)
    need_face = bool(settings.get("face_tracking_enabled", True)) and not media_ai.has_face_model(MODELS_DIR)
    if not need_hl and not need_face:
        with _MODEL_SETUP_LOCK:
            MODEL_SETUP.update(state="ready", pct=100, msg="Alle lokalen KI-Modelle sind bereit.", all_ready=True)
        if print_console:
            print("[OK] Lokale KI-Modelle bereits vorhanden (Offline-Betrieb bereit).")
        return None
    if not settings.get("ai_allow_model_download", True):
        with _MODEL_SETUP_LOCK:
            MODEL_SETUP.update(state="skipped", pct=0, msg="Automatischer Modell-Download ist in den Einstellungen deaktiviert.")
        return None

    with _MODEL_SETUP_LOCK:
        if MODEL_SETUP["state"] == "downloading":
            return None
        MODEL_SETUP.update(state="downloading", pct=0, msg="Erststart: Lade lokale KI-Modelle im Hintergrund...", all_ready=False)

    def _worker():
        last_pct = {"val": -1}

        def _progress(msg, current, total):
            pct = int(100 * current / total) if total and total > 1 else 0
            with _MODEL_SETUP_LOCK:
                MODEL_SETUP.update(state="downloading", pct=min(99, pct), msg=msg)
            if print_console and (pct >= last_pct["val"] + 15 or pct == 100):
                last_pct["val"] = pct
                print(f"[Setup] {msg} ({pct}%)")

        try:
            if need_face:
                media_ai.ensure_face_model(MODELS_DIR, progress=_progress, allow_download=True)
            if need_hl:
                media_ai._download_highlight_model(MODELS_DIR, progress=_progress, allow_download=True)
            ready = media_ai.get_models_status(MODELS_DIR)["all_ready"]
            with _MODEL_SETUP_LOCK:
                MODEL_SETUP.update(state="ready" if ready else "partial", pct=100, msg="Alle lokalen KI-Modelle sind bereit (Offline-Modus aktiv).", all_ready=ready)
            if print_console:
                print("[OK] Lokale KI-Modelle heruntergeladen – ab jetzt voll offline nutzbar.")
        except Exception as exc:
            with _MODEL_SETUP_LOCK:
                MODEL_SETUP.update(state="offline_fallback", pct=0, msg=f"Offline-Hinweis: KI-Modelle konnten nicht geladen werden ({exc}). PreachCut nutzt solange den Fallback.")
            if print_console:
                print(f"[HINWEIS] KI-Modelle konnten aktuell nicht geladen werden ({exc}). PreachCut läuft weiter mit Fallback.")

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t


def generate_custom_thumbnail_job(p):
    job, ui_lang, sid = JOBS[p["jid"]], p.get("ui_lang", "de"), p["sid"]
    d = WORK / sid
    OUT.mkdir(exist_ok=True)
    brand = get_brand()
    try:
        job["msg"], job["pct"] = get_msg(ui_lang, "thumb_building"), 15
        best_scene = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        if p.get("force_new_scene"):
            best_scene.unlink(missing_ok=True)
        if p.get("moment_file") and (OUT / Path(p["moment_file"]).name).exists():
            shutil.copy(str(OUT / Path(p["moment_file"]).name), str(best_scene))
        if p.get("use_profile_photo"):
            from .team import active_profile_photo
            photo = active_profile_photo()
            if photo:
                shutil.copy(str(photo), str(best_scene))
        if not best_scene.exists():
            v_files = list(d.glob("video.*"))
            if v_files:
                result = extract_best_thumbnail(v_files[0], best_scene, job=job, moments_dir=OUT)
                if isinstance(result, list):
                    p["_thumbnail_moments"] = result
        if not best_scene.exists():
            # Kein passender Moment im Video: Backup-Bild aus dem Profil
            from .team import active_profile_photo
            photo = active_profile_photo()
            if photo:
                shutil.copy(str(photo), str(best_scene))
        tpl_path = None
        if p.get("template_file") and (d / Path(p["template_file"]).name).exists():
            tpl_path = d / Path(p["template_file"]).name
        elif brand.get("thumbnail_template_file") and (BASE / brand["thumbnail_template_file"]).exists():
            tpl_path = BASE / brand["thumbnail_template_file"]
        if tpl_path is None:
            from .library import active_element_path
            tpl_path = active_element_path("thumbnail")
        out_custom = OUT / "Sermon_Thumbnail_Custom.jpg"
        plan = load_session_plan(sid)
        first_ref = next((seg.get("ref") for seg in (plan.get("segments") or [])
                          if seg.get("ref") and not str(seg["ref"]).lower().startswith("tag:")), "")
        variants = build_thumbnail_variants(
            best_scene, OUT, p.get("thumb_title") or "Predigt",
            ref=first_ref, tpl_path=tpl_path)
        shutil.copy(str(OUT / variants[0]["file"]), str(out_custom))
        if p.get("_thumbnail_moments"):
            plan["thumbnail_moments"] = p["_thumbnail_moments"]
        plan["thumbnail_variants"] = variants
        plan["thumbnail_selected"] = variants[0]["file"]
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "thumb_done"),
                   thumbnail=out_custom.name, thumbnail_variants=variants,
                   thumbnail_moments=plan.get("thumbnail_moments") or [])
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Thumbnail-Erstellung")


def analyze(p):
    job, d, sid = JOBS[p["jid"]], WORK / p["sid"], p["sid"]
    lang_code, ui_lang = p.get("language", "de"), p.get("ui_lang", "de")
    lang_config = load_language_config(lang_code)
    settings = get_settings()
    max_chars = int(get_brand().get("short_overlay", {}).get("max_chars_per_part", 115))
    try:
        words_file = d / "words.json"
        # Transkript-Cache: gleiche Aufnahme (Größe + Anfang/Ende-Hash)
        # nicht erneut transkribieren – spart bei Neustart/Wiederholung Minuten.
        cache_file = None
        try:
            import hashlib
            vp = next(d.glob("video.*"), None)
            if vp and not p.get("force_retranscribe", False):
                h = hashlib.sha256()
                with open(vp, "rb") as fh:
                    h.update(fh.read(1024 * 1024))
                    fh.seek(max(0, vp.stat().st_size - 1024 * 1024))
                    h.update(fh.read(1024 * 1024))
                key = f"{vp.stat().st_size}-{h.hexdigest()[:24]}-{lang_code}"
                cache_dir = WORK / "transcript_cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                cache_file = cache_dir / f"{key}.json"
                if not words_file.exists() and cache_file.exists():
                    words_file.write_text(cache_file.read_text(encoding="utf-8"), encoding="utf-8")
                    job["msg"] = "Transkript aus Cache geladen – keine neue Transkription nötig."
        except Exception:
            cache_file = None
        if words_file.exists() and not p.get("force_retranscribe", False):
            job["msg"] = get_msg(ui_lang, "loading_prev")
            all_word_objs = json.loads(words_file.read_text(encoding="utf-8"))
            words = [(w["start"], w["word"]) for w in all_word_objs]
        else:
            check_whisper_av_compatibility()
            from faster_whisper import WhisperModel
            job["msg"] = get_msg(ui_lang, "loading_model", lang=lang_code.upper())
            try:
                model = WhisperModel("base", device="cuda", compute_type="float16")
            except Exception:
                model = WhisperModel("base", device="cpu", compute_type="int8")
            video_path = next(d.glob("video.*"))
            from .textquality import whisper_initial_prompt
            segs, info = model.transcribe(
                str(video_path),
                language=lang_config.get("whisper_language", lang_code),
                vad_filter=True,
                word_timestamps=True,
                initial_prompt=whisper_initial_prompt(),
            )
            words, all_word_objs = [], []
            for sg in segs:
                if job.get("state") == "cancelled":
                    return
                for w in (sg.words or []):
                    wt = w.word.strip()
                    words.append((w.start, wt))
                    all_word_objs.append({"start": w.start, "end": w.end, "word": wt})
                job["pct"] = min(88, round(88 * sg.end / max(info.duration, 1)))
                job["msg"] = get_msg(ui_lang, "detecting", min=int(sg.end // 60), total=int(info.duration // 60))
            words_file.write_text(json.dumps(all_word_objs, ensure_ascii=False), encoding="utf-8")
            try:
                if cache_file:
                    cache_file.write_text(words_file.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass

        raw_refs = find_refs(words, lang_config, p.get("custom_tags", ""))
        video_path = next(d.glob("video.*"), None)
        plan = load_session_plan(sid)
        segments, candidates = [], []
        for idx, r in enumerate(raw_refs):
            t_val = float(r.get("t", 0.0))
            has_slide = detect_slide_in_video_calibrated(video_path, t_val) if video_path else False
            parts = split_scripture_for_short(r.get("ref"), r.get("text"), t_val, t_val + 25.0, max_chars=max_chars, word_objs=all_word_objs)
            segments.append({"id": f"seg_{idx+1}", "ref": r.get("ref"), "t": t_val, "text": r.get("text"), "slide_present_in_video": has_slide, "parts": parts})
            for p_idx, part in enumerate(parts):
                candidates.append({
                    "id": f"cand_{idx+1}_{p_idx+1}", "label": part["part_label"], "text": part["text"],
                    "start_sec": part["start_sec"], "end_sec": part["end_sec"],
                    "use_brand_overlay": has_slide, "selected": p_idx == 0 and idx == 0,
                    "source": "Bibelstelle/Tag" if ui_lang != "en" else "Reference/Tag"
                })

        # Optional local Qwen2 highlight suggestions via media_ai.py (no surprise download unless enabled)
        ai_highlights = []
        if settings.get("ai_highlights_enabled", True) and all_word_objs:
            duration = probe(video_path) if video_path else max((float(w.get("end", 0)) for w in all_word_objs), default=60.0)

            def _ai_progress(msg, cur, tot):
                job["msg"] = msg
                if tot:
                    job["pct"] = max(job.get("pct", 88), min(98, 88 + int(10 * (cur / max(tot, 1)))))

            model_notes = []
            ai_highlights = media_ai.suggest_highlights(
                all_word_objs,
                raw_refs,
                duration,
                MODELS_DIR,
                progress=_ai_progress,
                language=lang_code,
                allow_download=bool(settings.get("ai_allow_model_download", False)),
                runtime_notes=model_notes,
            )
            if model_notes:
                job["log"] = "\n\n".join(model_notes)
            for h_idx, hl in enumerate(ai_highlights):
                t_start = float(hl.get("t", 0.0))
                t_dur = float(hl.get("d", 40.0))
                has_slide = detect_slide_in_video_calibrated(video_path, t_start) if video_path else False
                candidates.append({
                    "id": f"ai_{hl.get('style', h_idx)}",
                    "label": hl.get("title", "Highlight"),
                    "text": hl.get("quote", ""),
                    "start_sec": round(t_start, 1),
                    "end_sec": round(t_start + t_dur, 1),
                    "use_brand_overlay": has_slide,
                    "selected": not candidates,
                    "source": hl.get("source", "KI-Vorschlag")
                })

        total_dur = probe(video_path) if video_path else max(
            (float(w.get("end", 0)) for w in all_word_objs), default=60.0)
        candidates = rank_short_candidates(candidates, all_word_objs, total_dur)
        plan["segments"], plan["short_candidates"], plan["ai_highlights"] = segments, candidates, ai_highlights
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), refs=raw_refs, session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Analyse/Transkription")


def render_short_only_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    from .debuglog import reset as _debug_reset, log as _dlog
    _debug_reset(sid)
    _dlog("Agentenlauf gestartet")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        if p.get("short_candidates") is not None:
            plan["short_candidates"] = p["short_candidates"]
            save_session_plan(sid, plan)
        candidates = plan.get("short_candidates") or []
        chosen = p.get("candidate") or next((c for c in candidates if c.get("selected")), candidates[0] if candidates else None)
        out_short = OUT / "Sermon_Highlight_Short_9x16.mp4"
        render_short_clip(src, d, out_short, chosen, probe(src), job, ui_lang, 15, 98)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[out_short.name], session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Short-Rendering")


def apply_long_slide_overlay_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    try:
        src_long = OUT / "Sermon_Longversion_16x9.mp4"
        if not src_long.exists():
            raise FileNotFoundError("Sermon_Longversion_16x9.mp4 fehlt noch.")
        start_sec = max(0.0, float(p.get("start_sec", 0.0)))
        end_sec = max(start_sec + 1.0, float(p.get("end_sec", start_sec + 15.0)))
        slide_img = d / Path(p.get("slide_file", "")).name if p.get("slide_file") else (d / "long_slide_overlay.jpg")
        if not slide_img.exists():
            render_brand_short_overlay_image(p.get("ref") or "Folie", p.get("text") or "", slide_img)
        apply_long_slide_overlay(src_long, slide_img, start_sec, end_sec, job, 15, 70)
        src_video = next(d.glob("video.*"), None)
        diag_event = update_slide_fingerprints_and_report(src_video, start_sec, 1, slide_image_path=slide_img)
        overlapping = find_overlapping_shorts(plan, start_sec, end_sec)
        affected_ids = {item["candidate"]["id"] for item in overlapping}
        short_rerendered = False
        if affected_ids:
            for cand in (plan.get("short_candidates") or []):
                if cand.get("id") in affected_ids:
                    cand["use_brand_overlay"], cand["patched_slide_file"] = True, slide_img.name
            if not pause_for_checkpoints or p.get("auto_rerender_short", False):
                chosen = next((c for c in (plan.get("short_candidates") or []) if c.get("id") in affected_ids and c.get("selected")), overlapping[0]["candidate"])
                render_short_clip(src_video, d, OUT / "Sermon_Highlight_Short_9x16.mp4", chosen, probe(src_video), job, ui_lang, 72, 96)
                short_rerendered = True
        plan.setdefault("long_slide_overlays", []).append({"start_sec": start_sec, "end_sec": end_sec, "ref": p.get("ref", ""), "file": slide_img.name, "affected_short_ids": sorted(affected_ids), "short_rerendered": short_rerendered, "diagnostics": diag_event})
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=[src_long.name], session_plan=plan, overlapping_shorts=overlapping, short_rerendered=short_rerendered, diagnostics=diag_event)
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Langversion mit Folien-Overlay")


def process(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        trim_start = max(0.0, float(p.get("trim_start", plan.get("trim", {}).get("start_sec", 0.0)) or 0.0))
        trim_end = min(total_dur, float(p["trim_end"])) if p.get("trim_end") is not None else total_dur
        active_dur = max(1.0, trim_end - trim_start)
        OUT.mkdir(parents=True, exist_ok=True)
        # Vorschau zuerst: gleiche Schnitte/Einblendungen, aber 480p/540x960
        # und schnellster Encode. Erst nach der Review wird final gerendert –
        # so wird keine Rechenzeit für ein Ergebnis verbrannt, das der Nutzer
        # ohnehin noch ändern möchte.
        preview = bool(p.get("preview", False))
        suffix = "_Vorschau" if preview else ""
        out_main = OUT / f"Sermon_Longversion_16x9{suffix}.mp4"
        out_short = OUT / f"Sermon_Highlight_Short_9x16{suffix}.mp4"
        out_thumb = OUT / "Sermon_Thumbnail_Best_Scene.jpg"
        if preview:
            job["msg"] = "Schnelle Vorschau wird gerendert (480p) …"
        intro_title = (plan.get("youtube") or {}).get("title") or derive_topic_from_segments(
            plan.get("segments"), church_name=get_brand().get("church_name") or "Predigt")
        intro_offset = INTRO_CARD_DURATION if get_settings().get("intro_card_enabled", True) else 0.0
        srt_path = write_srt_subtitles(d, OUT / "Sermon_Untertitel.srt", trim_start, active_dur,
                                       time_offset=intro_offset)
        candidates = plan.get("short_candidates") or []
        # Beste, inhaltlich unterschiedliche Shorts rendern (Standard: 3).
        # Der beste landet zusätzlich unter dem bisherigen Dateinamen,
        # damit Vorschau/Upload unverändert funktionieren.
        try:
            short_count = max(1, min(3, int(get_settings().get("short_count", 3))))
        except Exception:
            short_count = 3
        picked = pick_distinct_shorts(candidates, count=short_count)
        # Langversion läuft parallel zu den Shorts (GPU/CPU teilen sich
        # die Arbeit, statt dass die Shorts auf die Langversion warten).
        from concurrent.futures import ThreadPoolExecutor as _Pool
        _long_pool = _Pool(max_workers=1)
        _long_future = _long_pool.submit(
            render_long_video, src, out_main, trim_start, active_dur, job, ui_lang, 10, 74,
            segments=plan.get("segments"), session_dir=d, intro_title=intro_title,
            preview=preview)
        rendered_shorts = []
        if not picked:
            render_short_clip(src, d, out_short, None, total_dur, job, ui_lang, 76, 92, preview=preview)
            rendered_shorts.append({"file": out_short.name, "label": "Highlight",
                                    "start_sec": None, "end_sec": None, "score": None,
                                    "score_reasons": []})
        else:
            # Shorts parallel rendern (FFmpeg-Prozesse laufen nebeneinander,
            # besonders mit Hardware-Encoder ein großer Zeitgewinn).
            from concurrent.futures import ThreadPoolExecutor
            job["msg"] = f"Rendere {len(picked)} Shorts parallel …"
            def _render_one(idx_cand):
                idx, cand = idx_cand
                out_i = OUT / f"Sermon_Short_{idx + 1}_9x16{suffix}.mp4"
                render_short_clip(src, d, out_i, cand, total_dur, job, ui_lang, 76, 92, preview=preview)
                return idx, out_i
            with ThreadPoolExecutor(max_workers=min(3, len(picked))) as pool:
                results = dict(pool.map(_render_one, enumerate(picked)))
            if results.get(0):
                shutil.copy(str(results[0]), str(out_short))
            for idx, cand in enumerate(picked):
                rendered_shorts.append({
                    "file": results[idx].name,
                    "label": cand.get("label") or "Highlight",
                    "start_sec": cand.get("start_sec"),
                    "end_sec": cand.get("end_sec"),
                    "duration_sec": cand.get("duration_sec"),
                    "score": cand.get("score"),
                    "score_reasons": cand.get("score_reasons") or [],
                })
        _t_shorts = time.time()
        _long_future.result()
        print(f"[Zeit] Langversion (parallel zu Shorts) fertig nach {time.time() - _t_shorts:.1f}s Wartezeit", flush=True)
        _long_pool.shutdown(wait=False)
        # Container normalisieren, damit Browser Dauer/Vorschau korrekt zeigen
        job["msg"] = "Videos werden für die Vorschau vorbereitet …"
        for rendered in dict.fromkeys([out_main, out_short] + [OUT / r["file"] for r in rendered_shorts]):
            if rendered.exists():
                normalize_mp4_container(rendered)
        plan["rendered_shorts"] = rendered_shorts
        plan["preview_render"] = preview
        plan["preview_files"] = {"long": out_main.name, "short": out_short.name} if preview else None
        # Sprecher-Ausschnitt wiederverwenden statt bei jedem Render
        # (Vorschau + final) erneut 220 Stellen zu prüfen.
        has_thumb = out_thumb.exists() and out_thumb.stat().st_size > 0
        moments_exist = (OUT / "Sermon_Thumbnail_Moment_1.jpg").exists()
        if not has_thumb or not moments_exist:
            result = extract_best_thumbnail(src, out_thumb, job=job, moments_dir=OUT)
            has_thumb = bool(result)
            if isinstance(result, list):
                plan["thumbnail_moments"] = result
        plan["subtitles"] = srt_path.name if srt_path else None
        if preview:
            # QC erst am finalen Render – 480p würde sonst zu Recht warnen.
            plan["qc_report"] = []
        else:
            job["msg"] = "Qualitäts-Check läuft …"
            plan["qc_report"] = build_qc_report(plan, job=job)
        save_session_plan(sid, plan)
        files = [out_main.name, out_short.name] + [r["file"] for r in rendered_shorts] \
            + ([srt_path.name] if srt_path else [])
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "done"), files=files,
                   subtitles=srt_path.name if srt_path else None,
                   thumbnail=out_thumb.name if has_thumb else None,
                   session_plan=plan)
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Rendering (Langversion + Short)")



def render_more_shorts_job(p):
    """Drei weitere Short-Varianten nach Bedarf (nächste Kandidaten)."""
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    plan = load_session_plan(sid)
    try:
        src = next(d.glob("video.*"))
        total_dur = probe(src)
        preview = bool(plan.get("preview_render"))
        suffix = "_Vorschau" if preview else ""
        rendered = plan.get("rendered_shorts") or []
        used_starts = [r.get("start_sec") for r in rendered if r.get("start_sec") is not None]
        candidates = [c for c in (plan.get("short_candidates") or [])
                      if all(abs(float(c.get("start_sec") or 0) - float(u)) > 5 for u in used_starts)]
        picked = pick_distinct_shorts(candidates, count=3)
        if not picked:
            raise RuntimeError("Keine weiteren Short-Kandidaten gefunden.")
        from concurrent.futures import ThreadPoolExecutor
        base = len(rendered)
        job["msg"] = f"Rendere {len(picked)} weitere Shorts …"
        def _one(idx_cand):
            idx, cand = idx_cand
            out_i = OUT / f"Sermon_Short_{base + idx + 1}_9x16{suffix}.mp4"
            render_short_clip(src, d, out_i, cand, total_dur, job, ui_lang, 10, 95, preview=preview)
            normalize_mp4_container(out_i)
            return {"file": out_i.name, "label": cand.get("label") or "Highlight",
                    "start_sec": cand.get("start_sec"), "end_sec": cand.get("end_sec"),
                    "duration_sec": cand.get("duration_sec"), "score": cand.get("score"),
                    "score_reasons": cand.get("score_reasons") or []}
        with ThreadPoolExecutor(max_workers=min(3, len(picked))) as pool:
            new_shorts = list(pool.map(_one, enumerate(picked)))
        plan["rendered_shorts"] = rendered + new_shorts
        save_session_plan(sid, plan)
        job.update(state="done", pct=100, msg="Weitere Shorts fertig.",
                   files=[r["file"] for r in new_shorts], session_plan=plan)
    except Exception:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Weitere Shorts")

def _run_subjob(parent_job, sub_jid, fn, payload, start_pct, end_pct):
    sub_job = {"state": "run", "pct": 0, "msg": parent_job.get("msg", ""), "files": [], "refs": []}
    JOBS[sub_jid] = sub_job
    stop_sync = threading.Event()

    def sync_progress():
        while not stop_sync.wait(0.35):
            if parent_job.get("state") == "cancelled":
                sub_job["state"] = "cancelled"
                return
            sub_pct = float(sub_job.get("pct") or 0)
            parent_job["pct"] = min(99, round(start_pct + (end_pct - start_pct) * (sub_pct / 100.0)))
            if sub_job.get("msg"):
                parent_job["msg"] = sub_job["msg"]

    sync_thread = threading.Thread(target=sync_progress, daemon=True)
    sync_thread.start()
    _t0 = time.time()
    try:
        fn(payload)
    finally:
        from .debuglog import log as _dlog
        _dlog(f"Stufe {fn.__name__}: {time.time() - _t0:.1f}s")
        stop_sync.set()
        sync_thread.join(timeout=1.0)

    if parent_job.get("state") == "cancelled" or sub_job.get("state") == "cancelled":
        raise InterruptedError("Cancelled")
    if sub_job.get("state") == "error":
        raise RuntimeError(sub_job.get("msg") or f"Teiljob {sub_jid} fehlgeschlagen")
    if sub_job.get("log"):
        parent_job["log"] = sub_job["log"]
    parent_job["pct"] = end_pct
    return sub_job


def compute_agent_trim(session_dir, duration):
    """Schnittpunkte für den Agenten bestimmen.

    Mit intelligentem Trim (Standard) kommen Anfang/Ende aus dem
    Transkript: erster gesprochener Satz minus Reserve, letzter plus
    Reserve – statt pauschal 15 s vorne und 10 s hinten abzuschneiden,
    was Begrüßung/Schlusssegen treffen oder Leerlauf stehen lassen kann.
    Sicherheitsgrenzen: höchstens 120 s vorne bzw. 180 s hinten werden
    entfernt, und die verbleibende Länge muss plausibel sein. Ohne
    Transkript oder bei deaktivierter Einstellung gilt das alte Verhalten.
    """
    duration = float(duration or 0.0)
    fallback = {
        "start_sec": 15.0 if duration > 90 else 0.0,
        "end_sec": max(10.0, duration - 10.0) if duration > 90 else duration,
        "source": "agent",
    }
    if duration <= 90 or not get_settings().get("smart_trim_enabled", True):
        return fallback
    words_file = Path(session_dir) / "words.json"
    try:
        words = json.loads(words_file.read_text(encoding="utf-8"))
        starts = [float(w["start"]) for w in words if w.get("start") is not None]
        ends = [float(w["end"]) for w in words if w.get("end") is not None]
    except Exception:
        return fallback
    if not starts or not ends:
        return fallback
    speech_start, speech_end = min(starts), max(ends)
    # Aufbau vor der Predigt weg: kurze Wortmeldung (z. B. Person im Bild,
    # die noch etwas sagt), dann Pause, dann beginnt die Predigt richtig.
    # Isolierte Anfangs-Sprache vor einer deutlichen Pause wird übersprungen.
    try:
        ordered = sorted((float(w["start"]), float(w["end"])) for w in words
                         if w.get("start") is not None and w.get("end") is not None)
        for i in range(len(ordered) - 1):
            gap = ordered[i + 1][0] - ordered[i][1]
            before_words = i + 1
            before_span = ordered[i][1] - ordered[0][0]
            if (ordered[i + 1][0] <= 240 and gap >= 2.5
                    and (before_words <= 25 or before_span <= 20)
                    and ordered[i + 1][0] > speech_start + 3):
                speech_start = ordered[i + 1][0]
            elif ordered[i + 1][0] > 240:
                break
    except Exception:
        pass
    start_sec = max(0.0, min(speech_start - 0.8, 120.0))
    end_sec = min(duration, max(speech_end + 1.2, duration - 180.0))
    if start_sec < 0.3:
        start_sec = 0.0
    # Plausibilität: Es muss der überwiegende Teil der Aufnahme übrig
    # bleiben, sonst war das Transkript vermutlich unvollständig.
    if end_sec - start_sec < max(60.0, duration * 0.5):
        return fallback
    return {
        "start_sec": round(start_sec, 2),
        "end_sec": round(end_sec, 2),
        "source": "agent_smart",
        "speech_start_sec": round(speech_start, 2),
        "speech_end_sec": round(speech_end, 2),
    }



def run_agent_workflow_job(p):
    sid, job, d, ui_lang = p["sid"], JOBS[p["jid"]], WORK / p["sid"], p.get("ui_lang", "de")
    settings = get_settings()
    pause_for_checkpoints = p.get("pause_for_checkpoints", settings.get("agent_pause_for_checkpoints", True))
    plan = load_session_plan(sid)
    words_file = d / "words.json"
    custom_tags = p.get("custom_tags")
    if custom_tags is None:
        custom_tags = ", ".join(settings.get("analysis_tags") or [])
    try:
        src = next(d.glob("video.*"), None)
        if src and (not words_file.exists() or not plan.get("segments")):
            _run_subjob(
                job,
                p["jid"] + "_a",
                analyze,
                {"sid": sid, "jid": p["jid"] + "_a", "ui_lang": ui_lang, "language": p.get("language", "de"), "custom_tags": custom_tags},
                5, 42
            )
            plan = load_session_plan(sid)
        slide_hits = [s for s in (plan.get("segments") or []) if s.get("slide_present_in_video")]
        slides_detected = len(slide_hits) > 0
        if src:
            dur = probe(src)
            plan["trim"] = compute_agent_trim(d, dur)
        if src:
            try:
                from .branding import apply_video_colors_if_no_branding
                video_colors = apply_video_colors_if_no_branding(src)
                if video_colors:
                    print(f"[Branding] Keine Markenfarbe hinterlegt – Farbe aus dem Video übernommen: {video_colors['primary']}", flush=True)
                    plan["brand_colors_from_video"] = video_colors
            except Exception as exc:
                print(f"[Branding] Video-Farbe nicht ermittelt: {exc}", flush=True)
        brand = get_brand()
        topic = derive_topic_from_segments(plan.get("segments"), church_name=brand.get("church_name") or "Predigt", custom_tags=custom_tags)
        yt_assist = build_youtube_assist({"ui_lang": ui_lang, "title": topic, "prompt": p.get("prompt") or "", "custom_addition": p.get("custom_addition") or ""})
        plan["youtube"]["title_suggestions"] = yt_assist["title_suggestions"]
        plan["youtube"]["title"] = yt_assist["title_suggestions"][0]
        intro_offset = INTRO_CARD_DURATION if settings.get("intro_card_enabled", True) else 0.0
        chapters = build_chapters(plan.get("segments"), plan["trim"]["start_sec"], ui_lang,
                                  time_offset=intro_offset)
        plan["chapters"] = chapters
        description = yt_assist["description"]
        chapter_block = chapters_description_block(chapters, ui_lang)
        if chapter_block:
            description = description + "\n\n" + chapter_block
        plan["youtube"]["description"] = description
        plan["slides_check"] = {
            "slides_detected": slides_detected,
            "needs_slide_intervention": bool(src) and not slides_detected,
            "notice": "Folien im Video erkannt." if slides_detected else "Keine Folien im Video erkannt – Gemeinde-Layer kann beim Short einzeln umgeschaltet werden."
        }
        save_session_plan(sid, plan)
        if src:
            _run_subjob(
                job,
                p["jid"] + "_r",
                process,
                {"sid": sid, "jid": p["jid"] + "_r", "ui_lang": ui_lang, "trim_start": plan["trim"]["start_sec"], "trim_end": plan["trim"]["end_sec"],
                 "preview": bool(settings.get("preview_first_enabled", True))},
                45, 88
            )
        plan = load_session_plan(sid)
        _run_subjob(
            job,
            p["jid"] + "_t",
            generate_custom_thumbnail_job,
            {"sid": sid, "jid": p["jid"] + "_t", "ui_lang": ui_lang, "thumb_title": plan["youtube"]["title"]},
            90, 98
        )
        plan = load_session_plan(sid)
        if plan.get("preview_render"):
            plan["qc_report"] = []
            job["msg"] = "Vorschau fertig – bitte prüfen, dann final rendern."
        else:
            job["msg"] = "Qualitäts-Check läuft …"
            plan["qc_report"] = build_qc_report(plan, job=job)
        save_session_plan(sid, plan)
        send_completion_email(f"PreachCut fertig: {plan['youtube']['title']}", f"Session {sid} abgeschlossen.")
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "agent_done"), session_plan=plan, pause_for_checkpoints=bool(pause_for_checkpoints))
    except InterruptedError:
        job.update(state="cancelled", msg=get_msg(ui_lang, "cancelled"))
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "Agentenlauf")


def upload_to_youtube_job(p):
    job, ui_lang = JOBS[p["jid"]], p.get("ui_lang", "de")
    try:
        youtube = get_youtube_service()
        from googleapiclient.http import MediaFileUpload
        video_path = OUT / p.get("file", "Sermon_Longversion_16x9.mp4")
        body = {"snippet": {"title": (p.get("title") or "Predigt")[:100], "description": p.get("description", ""), "categoryId": "22"}, "status": {"privacyStatus": p.get("privacy_status", "unlisted"), "selfDeclaredMadeForKids": False}}
        media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=4 * 1024 * 1024)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                job["pct"] = 25 + int(status.progress() * 60)
        video_id = response.get("id")
        thumb_path = OUT / Path(p.get("thumbnail_file") or "Sermon_Thumbnail_Custom.jpg").name
        if thumb_path.exists() and video_id:
            youtube.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")).execute()
        job.update(state="done", pct=100, msg=get_msg(ui_lang, "yt_done"), youtube_url=f"https://youtu.be/{video_id}" if video_id else None)
    except Exception as e:
        if job.get("state") != "cancelled":
            _mark_job_error(job, "YouTube-Upload")
