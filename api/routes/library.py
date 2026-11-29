"""
Library API — hard-link tree generation.

GET  /api/library/status   — prerequisite counts + current/last generation info
POST /api/library/generate — start background generation (returns immediately)
"""

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, jsonify, current_app
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url
from common import cover_tracker
from common.library_gen import generate_library as _run_gen
from common.models import (
    CDTrack, Disc, DiscStatus, DiscType, EncodeJob, EncodeProfile,
    JobStatus, Setting, naive_utcnow,
)

library_bp = Blueprint("library", __name__)
log = logging.getLogger(__name__)

# Settings keys — persistent job state
_KEY_LAST_GENERATED = "library_last_generated"
_KEY_LAST_STATS = "library_last_stats"
_KEY_GEN_STATUS = "library_gen_status"
_KEY_GEN_PROGRESS = "library_gen_progress"
_KEY_GEN_HEARTBEAT = "library_gen_heartbeat"
_KEY_GEN_STARTED = "library_gen_started_at"
_KEY_GEN_ERROR = "library_gen_error"

_GEN_STALE_SECONDS = 120


def _get_setting(session, key: str) -> str:
    row = session.get(Setting, key)
    return row.value if row else ""


def _set_setting(session, key: str, value: str) -> None:
    row = session.get(Setting, key)
    if row:
        row.value = value
    else:
        session.add(Setting(key=key, value=value))


def _effective_gen_status(raw: str | None, heartbeat: str) -> str:
    if not raw or raw == "idle":
        return "idle"
    if raw != "running":
        return raw  # "done" | "failed"
    if not heartbeat:
        return "interrupted"
    try:
        hb_dt = datetime.fromisoformat(heartbeat)
        if (naive_utcnow() - hb_dt).total_seconds() > _GEN_STALE_SECONDS:
            return "interrupted"
    except ValueError:
        return "interrupted"
    return "running"


@library_bp.route("/status", methods=["GET"])
def get_status():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    # ── Prerequisites ─────────────────────────────────────────────────────────
    dvds_unmatched = session.scalar(
        select(func.count(Disc.id)).where(
            Disc.type == DiscType.dvd,
            Disc.catalog_id.is_(None),
            Disc.status == DiscStatus.ripped,
        )
    ) or 0

    cds_unidentified = session.scalar(
        select(func.count(Disc.id)).where(
            Disc.type == DiscType.cd,
            Disc.album_title.is_(None),
            Disc.status == DiscStatus.ripped,
        )
    ) or 0

    cd_tracks_untitled = session.scalar(
        select(func.count(CDTrack.id))
        .join(Disc, CDTrack.disc_id == Disc.id)
        .where(
            Disc.type == DiscType.cd,
            Disc.status == DiscStatus.ripped,
            CDTrack.title.is_(None),
        )
    ) or 0

    dvd_encodes_pending = session.scalar(
        select(func.count(EncodeJob.id))
        .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
        .where(
            EncodeProfile.media_type == "dvd",
            EncodeJob.status.in_([JobStatus.queued, JobStatus.running]),
        )
    ) or 0

    cd_encodes_pending = session.scalar(
        select(func.count(EncodeJob.id))
        .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
        .where(
            EncodeProfile.media_type == "cd",
            EncodeJob.status.in_([JobStatus.queued, JobStatus.running]),
        )
    ) or 0

    _ripping_statuses = [
        DiscStatus.queued, DiscStatus.ripping, DiscStatus.building, DiscStatus.identifying,
    ]
    dvds_not_ripped = session.scalar(
        select(func.count(Disc.id)).where(
            Disc.type == DiscType.dvd, Disc.status.in_(_ripping_statuses),
        )
    ) or 0

    cds_not_ripped = session.scalar(
        select(func.count(Disc.id)).where(
            Disc.type == DiscType.cd, Disc.status.in_(_ripping_statuses),
        )
    ) or 0

    cfg = current_app.config["DISCRIPPER_CFG"]
    covers_dir_status = Path(cfg["storage"]["datastore_root"]) / "cd_store" / "covers"
    cd_covers_fetching = cover_tracker.count(covers_dir_status)

    prerequisites = {
        "dvds_unmatched": dvds_unmatched,
        "cds_unidentified": cds_unidentified,
        "cd_tracks_untitled": cd_tracks_untitled,
        "dvd_encodes_pending": dvd_encodes_pending,
        "cd_encodes_pending": cd_encodes_pending,
        "dvds_not_ripped": dvds_not_ripped,
        "cds_not_ripped": cds_not_ripped,
        "cd_covers_fetching": cd_covers_fetching,
    }
    ready = all(v == 0 for v in prerequisites.values())

    # ── Generation job state ──────────────────────────────────────────────────
    raw_gen = _get_setting(session, _KEY_GEN_STATUS)
    gen_hb = _get_setting(session, _KEY_GEN_HEARTBEAT)
    gen_status = _effective_gen_status(raw_gen, gen_hb)
    gen_progress_raw = _get_setting(session, _KEY_GEN_PROGRESS)
    gen_started = _get_setting(session, _KEY_GEN_STARTED)
    gen_error = _get_setting(session, _KEY_GEN_ERROR) or None

    try:
        gen_progress = json.loads(gen_progress_raw) if gen_progress_raw else None
    except ValueError:
        gen_progress = None

    # ── Last generation ───────────────────────────────────────────────────────
    last_generated = _get_setting(session, _KEY_LAST_GENERATED) or None
    last_stats_raw = _get_setting(session, _KEY_LAST_STATS)
    try:
        last_stats = json.loads(last_stats_raw) if last_stats_raw else None
    except ValueError:
        last_stats = None

    return jsonify({
        "prerequisites": prerequisites,
        "ready": ready,
        "last_generated": last_generated,
        "last_stats": last_stats,
        "gen_status": gen_status,
        "gen_progress": gen_progress,
        "gen_heartbeat": gen_hb or None,
        "gen_started_at": gen_started or None,
        "gen_error": gen_error,
    })


@library_bp.route("/generate", methods=["POST"])
def generate_library():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config["DISCRIPPER_CFG"]
    db_url = get_db_url(cfg)
    datastore_root = cfg["storage"]["datastore_root"]

    # Atomic start: SELECT FOR UPDATE prevents two gunicorn workers racing.
    status_row = session.scalar(
        select(Setting).where(Setting.key == _KEY_GEN_STATUS).with_for_update()
    )
    raw_status = status_row.value if status_row else "idle"
    gen_hb = _get_setting(session, _KEY_GEN_HEARTBEAT)
    current_status = _effective_gen_status(raw_status, gen_hb)

    if current_status == "running":
        session.rollback()
        return jsonify({"error": "already_running"}), 409

    now = naive_utcnow().isoformat()
    _set_setting(session, _KEY_GEN_STATUS, "running")
    _set_setting(session, _KEY_GEN_HEARTBEAT, now)
    _set_setting(session, _KEY_GEN_STARTED, now)
    _set_setting(session, _KEY_GEN_ERROR, "")
    _set_setting(session, _KEY_GEN_PROGRESS, json.dumps({
        "step": "Starting…", "discs_done": 0, "discs_total": 0,
    }))
    session.commit()

    t = threading.Thread(target=_run_library_gen, args=(db_url, datastore_root), daemon=True)
    t.start()

    return jsonify({"status": "started"}), 202


# ── Background generation ──────────────────────────────────────────────────────

def _run_library_gen(db_url: str, datastore_root: str) -> None:
    """Background thread: full library generation via common.library_gen."""
    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)

    def _hb(step: str, done: int, total: int) -> None:
        with Session() as s:
            _set_setting(s, _KEY_GEN_STATUS, "running")
            _set_setting(s, _KEY_GEN_PROGRESS, json.dumps({
                "step": step, "discs_done": done, "discs_total": total,
            }))
            _set_setting(s, _KEY_GEN_HEARTBEAT, naive_utcnow().isoformat())
            s.commit()

    try:
        stats = _run_gen(db_url, datastore_root, progress_callback=_hb)
        total_discs = stats.get("total_discs", 0)
        now_iso = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with Session() as s:
            _set_setting(s, _KEY_LAST_GENERATED, now_iso)
            _set_setting(s, _KEY_LAST_STATS, json.dumps(stats))
            _set_setting(s, _KEY_GEN_STATUS, "done")
            _set_setting(s, _KEY_GEN_HEARTBEAT, naive_utcnow().isoformat())
            _set_setting(s, _KEY_GEN_PROGRESS, json.dumps({
                "step": "Done", "discs_done": total_discs, "discs_total": total_discs,
            }))
            s.commit()

    except Exception as e:
        log.exception("Library generation failed")
        with Session() as s:
            _set_setting(s, _KEY_GEN_STATUS, "failed")
            _set_setting(s, _KEY_GEN_ERROR, str(e))
            _set_setting(s, _KEY_GEN_HEARTBEAT, naive_utcnow().isoformat())
            s.commit()
