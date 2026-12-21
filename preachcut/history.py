"""Paket 6: Verlauf, Job-Persistenz und Backup.

- Sitzungen liegen unter work/<sid>/session_plan.json und bleiben dort.
- Jobs werden nach work/jobs_snapshot.json geschrieben, damit ein
  Server-Neustart den Stand nicht löscht (laufende Jobs werden ehrlich
  als "unterbrochen" markiert, statt so zu tun, als liefen sie weiter).
- Backup: Einstellungen + Branding (+ optional Social-Tokens) als eine
  JSON-Datei sichern und wiederherstellen.
"""

import json
import time
from pathlib import Path

from .config import WORK, get_brand, get_settings, load_json_safe, save_brand, save_settings

JOBS_SNAPSHOT = WORK / "jobs_snapshot.json"


def list_sessions(limit=50):
    sessions = []
    if not WORK.exists():
        return sessions
    for plan_file in WORK.glob("*/session_plan.json"):
        sid = plan_file.parent.name
        plan = load_json_safe(plan_file, {})
        if not isinstance(plan, dict):
            continue
        title = ((plan.get("youtube") or {}).get("title") or "").strip()
        refs = [s.get("ref") for s in plan.get("segments") or [] if s.get("ref")]
        has_video = any(plan_file.parent.glob("video.*"))
        sessions.append({
            "sid": sid,
            "title": title or (refs[0] if refs else "Predigt (ohne Titel)"),
            "refs": refs[:3],
            "updated_at": plan_file.stat().st_mtime,
            "has_video": has_video,
            "shorts": len(plan.get("rendered_shorts") or []),
            "preview": bool(plan.get("preview_render")),
            "done": bool(plan.get("rendered_shorts") or plan.get("youtube")),
        })
    sessions.sort(key=lambda s: -s["updated_at"])
    return sessions[:limit]


def save_jobs_snapshot(jobs):
    try:
        WORK.mkdir(parents=True, exist_ok=True)
        snapshot = {}
        for jid, job in list(jobs.items()):
            snapshot[jid] = {k: v for k, v in job.items()
                             if k in ("state", "pct", "msg", "sid", "kind", "started_at", "files")}
        JOBS_SNAPSHOT.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def load_jobs_snapshot(jobs):
    snapshot = load_json_safe(JOBS_SNAPSHOT, {})
    if not isinstance(snapshot, dict):
        return 0
    restored = 0
    for jid, job in snapshot.items():
        if jid in jobs or not isinstance(job, dict):
            continue
        if job.get("state") == "run":
            job = {**job, "state": "error",
                   "msg": "Durch Server-Neustart unterbrochen – bitte Lauf erneut starten. "
                          "Transkript und Plan sind erhalten."}
        jobs[jid] = job
        restored += 1
    return restored


def export_backup(include_tokens=False):
    from .social import get_social
    social = get_social()
    if not include_tokens:
        social = {k: ("" if k.endswith("access_token") else v) for k, v in social.items()}
    return {
        "preachcut_backup": 1,
        "exported_at": time.time(),
        "settings": get_settings(),
        "brand": get_brand(),
        "social": social,
        "includes_tokens": bool(include_tokens),
    }


def import_backup(data):
    if not isinstance(data, dict) or data.get("preachcut_backup") != 1:
        raise ValueError("Das ist keine gültige PreachCut-Sicherung.")
    if isinstance(data.get("settings"), dict):
        save_settings(data["settings"])
    if isinstance(data.get("brand"), dict):
        save_brand(data["brand"])
    if isinstance(data.get("social"), dict):
        from .social import save_social
        save_social(data["social"])
    return True
