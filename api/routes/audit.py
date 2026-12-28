"""
Audit API — DB/filesystem consistency checks.
"""

import logging
import re
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path

from flask import Blueprint, jsonify, current_app
from sqlalchemy import select, func, update

from common.catalog_dups import compute_dup_roles, normalise_catalog_title
from common.encode_queue import create_encode_jobs
from common.models import (
    Catalog, Disc, DiscType, DiscStatus, Drive, RipJob, EncodeJob, EncodeProfile, JobStatus,
    RescueFile, RescueRun, Setting,
)

audit_bp = Blueprint("audit", __name__)
log = logging.getLogger(__name__)


def _disc_title(disc):
    return disc.temp_name or disc.album_title or f"Disc #{disc.id}"


@audit_bp.route("/create-missing-dvd-encode-jobs", methods=["POST"])
def create_missing_dvd_encode_jobs():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    created = 0
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.status.in_([DiscStatus.ripped, DiscStatus.done]),
            Disc.raw_path.isnot(None),
        )
    ).all():
        created += create_encode_jobs(session, disc.id, "dvd")
    return jsonify({"jobs_created": created})


@audit_bp.route("/create-missing-cd-encode-jobs", methods=["POST"])
def create_missing_cd_encode_jobs():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    created = 0
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.status.in_([DiscStatus.ripped, DiscStatus.done]),
            Disc.raw_path.isnot(None),
        )
    ).all():
        created += create_encode_jobs(session, disc.id, "cd")
    return jsonify({"jobs_created": created})


_TERMINAL_STATUSES = [DiscStatus.ripped, DiscStatus.done, DiscStatus.error, DiscStatus.identifying, DiscStatus.cancelled]
_ACTIVE_STATUSES = [DiscStatus.queued, DiscStatus.ripping, DiscStatus.building]


def _stale_disc_ids(session, disc_type):
    """Return IDs of discs with genuinely stale drive associations."""
    active_drive_ids = set(
        session.scalars(
            select(Disc.drive_id).where(
                Disc.status.in_(_ACTIVE_STATUSES),
                Disc.drive_id.isnot(None),
            )
        ).all()
    )
    ids = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == disc_type,
            Disc.status.in_(_TERMINAL_STATUSES),
            Disc.drive_id.isnot(None),
        )
    ).all():
        drive = disc.drive
        if drive is None or drive.media_present is False or disc.drive_id in active_drive_ids:
            ids.append(disc.id)
    return ids


@audit_bp.route("/fix-stale-dvd-drive-associations", methods=["POST"])
def fix_stale_dvd_drive_associations():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    ids = _stale_disc_ids(session, DiscType.dvd)
    if ids:
        session.execute(update(Disc).where(Disc.id.in_(ids)).values(drive_id=None))
        session.commit()
    return jsonify({"fixed": len(ids)})


@audit_bp.route("/fix-stale-cd-drive-associations", methods=["POST"])
def fix_stale_cd_drive_associations():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    ids = _stale_disc_ids(session, DiscType.cd)
    if ids:
        session.execute(update(Disc).where(Disc.id.in_(ids)).values(drive_id=None))
        session.commit()
    return jsonify({"fixed": len(ids)})


@audit_bp.route("/cleanup-orphaned-wav-dirs", methods=["POST"])
def cleanup_orphaned_wav_dirs():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config["DISCRIPPER_CFG"]
    store_root = Path(cfg["storage"]["datastore_root"])
    cd_raw = store_root / "cd_store" / "raw"

    all_cd_ids = set(
        session.scalars(select(Disc.id).where(Disc.type == DiscType.cd)).all()
    )

    deleted = 0
    errors = 0
    if cd_raw.exists():
        for entry in sorted(cd_raw.iterdir()):
            if entry.is_dir() and entry.name.isdigit():
                if int(entry.name) not in all_cd_ids:
                    try:
                        shutil.rmtree(entry)
                        deleted += 1
                    except Exception:
                        errors += 1

    return jsonify({"deleted": deleted, "errors": errors})


@audit_bp.route("/cleanup-orphaned-iso-dirs", methods=["POST"])
def cleanup_orphaned_iso_dirs():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config["DISCRIPPER_CFG"]
    store_root = Path(cfg["storage"]["datastore_root"])
    dvd_raw = store_root / "dvd_store" / "raw"

    # Orphaned = no disc row with that id exists (any type, not just dvd).
    all_disc_ids = set(session.scalars(select(Disc.id)).all())

    removed_empty = 0
    removed_nonempty = 0
    errors = 0

    if dvd_raw.exists():
        for entry in sorted(dvd_raw.iterdir()):
            if entry.is_dir() and entry.name.isdigit():
                if int(entry.name) not in all_disc_ids:
                    all_files = [f for f in entry.rglob("*") if f.is_file()]
                    is_empty = len(all_files) == 0
                    try:
                        shutil.rmtree(entry)
                        if is_empty:
                            removed_empty += 1
                            log.info("Removed empty orphaned ISO dir: %s", entry)
                        else:
                            removed_nonempty += 1
                            log.info(
                                "Removed non-empty orphaned ISO dir: %s (%d file(s))",
                                entry, len(all_files),
                            )
                    except Exception as exc:
                        errors += 1
                        log.error("Failed to remove orphaned ISO dir %s: %s", entry, exc)

    return jsonify({
        "removed_empty": removed_empty,
        "removed_nonempty": removed_nonempty,
        "errors": errors,
    })


@audit_bp.route("/cleanup-empty-failed-raw-dirs", methods=["POST"])
def cleanup_empty_failed_raw_dirs():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config["DISCRIPPER_CFG"]
    store_root = Path(cfg["storage"]["datastore_root"])
    dvd_raw = store_root / "dvd_store" / "raw"

    deleted = 0
    errors = 0

    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.status == DiscStatus.error,
        )
    ).all():
        raw_dir = dvd_raw / str(disc.id)
        if not raw_dir.is_dir():
            continue
        if any(f for f in raw_dir.rglob("*") if f.is_file()):
            continue  # has files; never auto-remove
        try:
            shutil.rmtree(raw_dir)
            deleted += 1
            log.info("Removed empty failed raw dir: %s", raw_dir)
        except Exception as exc:
            errors += 1
            log.error("Failed to remove empty failed raw dir %s: %s", raw_dir, exc)

    return jsonify({"deleted": deleted, "errors": errors})


def _rescued_disc_is_stale(session, disc) -> bool:
    """Return True if a rescued disc's rescue files are no longer needed.

    Stale iff no ddrescue run was created after the last successful
    Make ISO & Replace run.  installed_rip_job_id is NULL for rescued discs
    (the rescue worker clears it when installing a rescue ISO), so we use
    the make_iso_and_replace RescueRun timestamp instead.

    Fallback when no Make ISO run exists on record: stale if no uncleared
    ddrescue run is present (ongoing work would leave an uncleared run).
    """
    last_make_iso = session.scalar(
        select(RescueRun)
        .where(
            RescueRun.disc_id == disc.id,
            RescueRun.action == "make_iso_and_replace",
            RescueRun.status == "done",
        )
        .order_by(RescueRun.created_at.desc())
        .limit(1)
    )
    if last_make_iso is not None:
        later_ddrescue = session.scalar(
            select(RescueRun.id).where(
                RescueRun.disc_id == disc.id,
                RescueRun.action == "ddrescue",
                RescueRun.created_at > last_make_iso.created_at,
            ).limit(1)
        )
        return later_ddrescue is None

    # No Make ISO run on record — stale when no uncleared ddrescue runs remain.
    uncleared = session.scalar(
        select(RescueRun.id).where(
            RescueRun.disc_id == disc.id,
            RescueRun.action == "ddrescue",
            RescueRun.cleared_at.is_(None),
        ).limit(1)
    )
    return uncleared is None


@audit_bp.route("/", methods=["GET"])
def run_audit():
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config["DISCRIPPER_CFG"]

    store_root = Path(cfg["storage"]["datastore_root"])
    dvd_raw = store_root / "dvd_store" / "raw"
    cd_raw = store_root / "cd_store" / "raw"

    # ── DVD: possible duplicates (from post-rip fingerprint match or insertion label match) ─
    possible_dup_discs = session.scalars(
        select(Disc).where(Disc.possible_duplicate_of_id.isnot(None))
    ).all()
    possible_duplicates = []
    seen_pairs: set[frozenset] = set()
    for d in possible_dup_discs:
        pair = frozenset([d.id, d.possible_duplicate_of_id])
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        other = session.get(Disc, d.possible_duplicate_of_id)
        possible_duplicates.append({
            "disc_id": d.id,
            "disc_title": _disc_title(d),
            "disc_status": d.status,
            "disc_fingerprint": d.disc_fingerprint,
            "other_id": d.possible_duplicate_of_id,
            "other_title": _disc_title(other) if other else None,
            "other_status": other.status if other else None,
            "other_fingerprint": other.disc_fingerprint if other else None,
        })

    # ── DVD: unupgraded fingerprints (plain volume labels, not ifo: hashes) ─
    # These discs were ripped before the content-based ID rollout. Run
    # scripts/backfill_dvd_ids.py to clear them.
    legacy_fp_discs = session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.disc_fingerprint.isnot(None),
            ~Disc.disc_fingerprint.like("ifo:%"),
        ).order_by(Disc.id)
    ).all()
    legacy_fingerprints = [
        {
            "disc_id": d.id,
            "disc_title": _disc_title(d),
            "disc_fingerprint": d.disc_fingerprint,
            "disc_status": d.status,
        }
        for d in legacy_fp_discs
    ]

    # ── DVD: duplicate fingerprints ──────────────────────────────────────────
    dup_fp_rows = session.execute(
        select(Disc.disc_fingerprint, func.count(Disc.id).label("cnt"))
        .where(Disc.type == DiscType.dvd, Disc.disc_fingerprint.isnot(None))
        .group_by(Disc.disc_fingerprint)
        .having(func.count(Disc.id) > 1)
    ).all()
    duplicate_dvd_discs = []
    for row in dup_fp_rows:
        discs = session.scalars(
            select(Disc).where(
                Disc.disc_fingerprint == row.disc_fingerprint,
                Disc.type == DiscType.dvd,
            )
        ).all()
        duplicate_dvd_discs.append({
            "fingerprint": row.disc_fingerprint,
            "disc_ids": [d.id for d in discs],
            "titles": [_disc_title(d) for d in discs],
            "statuses": [d.status for d in discs],
        })

    # ── DVD: missing ISO files ───────────────────────────────────────────────
    missing_iso_files = []
    for disc in session.scalars(
        select(Disc).where(Disc.type == DiscType.dvd, Disc.raw_path.isnot(None))
    ).all():
        disc_dir = store_root / disc.raw_path
        if not disc_dir.exists() or not list(disc_dir.glob("*.iso")):
            missing_iso_files.append({
                "disc_id": disc.id,
                "title": _disc_title(disc),
                "status": disc.status,
                "raw_path": disc.raw_path,
            })

    # ── DVD: orphaned raw directories ────────────────────────────────────────
    # Orphaned = no disc row with that id exists (any type, not just dvd).
    # Using all disc IDs keeps directories for failed discs (which may have
    # no raw_path) from appearing here — they belong in the separate
    # "empty raw dirs for failed discs" check below.
    all_disc_ids = set(session.scalars(select(Disc.id)).all())
    orphaned_iso_dirs = []
    if dvd_raw.exists():
        for entry in sorted(dvd_raw.iterdir()):
            if entry.is_dir() and entry.name.isdigit():
                if int(entry.name) not in all_disc_ids:
                    files = sorted(f.name for f in entry.iterdir() if f.is_file())
                    size_bytes = sum(
                        f.stat().st_size for f in entry.rglob("*") if f.is_file()
                    )
                    orphaned_iso_dirs.append({
                        "dir_name": entry.name,
                        "path": str(entry.relative_to(store_root)),
                        "files": files,
                        "file_count": len(files),
                        "size_mb": round(size_bytes / 1_048_576, 1),
                    })

    # ── DVD: empty raw directories for failed discs ──────────────────────────
    # These are raw/<disc_id> dirs that exist but contain no files, belonging
    # to discs whose rip ended in error with no usable ISO produced.
    empty_failed_raw_dirs = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.status == DiscStatus.error,
        )
    ).all():
        raw_dir = dvd_raw / str(disc.id)
        if raw_dir.is_dir() and not any(f for f in raw_dir.rglob("*") if f.is_file()):
            empty_failed_raw_dirs.append({
                "disc_id": disc.id,
                "title": _disc_title(disc),
                "path": str(raw_dir.relative_to(store_root)),
            })

    # ── DVD: terminal status with null raw_path ──────────────────────────────
    null_raw_path = [
        {"disc_id": d.id, "title": _disc_title(d), "status": d.status}
        for d in session.scalars(
            select(Disc).where(
                Disc.type == DiscType.dvd,
                Disc.status.in_([DiscStatus.ripped, DiscStatus.done]),
                Disc.raw_path.is_(None),
            )
        ).all()
    ]

    # ── DVD: stale drive associations ────────────────────────────────────────
    _active_drive_ids = set(
        session.scalars(
            select(Disc.drive_id).where(
                Disc.status.in_(_ACTIVE_STATUSES),
                Disc.drive_id.isnot(None),
            )
        ).all()
    )
    stale_dvd_associations = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.status.in_(_TERMINAL_STATUSES),
            Disc.drive_id.isnot(None),
        )
    ).all():
        drive = disc.drive
        if drive is None or drive.media_present is False or disc.drive_id in _active_drive_ids:
            stale_dvd_associations.append({
                "disc_id": disc.id,
                "title": _disc_title(disc),
                "status": disc.status,
                "drive_id": disc.drive_id,
                "drive_label": drive.label if drive else None,
            })

    # ── DVD: duplicate working titles ────────────────────────────────────────
    dup_tn_rows = session.execute(
        select(func.lower(Disc.temp_name).label("name_lower"), func.count(Disc.id).label("cnt"))
        .where(Disc.type == DiscType.dvd, Disc.temp_name.isnot(None))
        .group_by(func.lower(Disc.temp_name))
        .having(func.count(Disc.id) > 1)
    ).all()
    duplicate_temp_names = []
    for row in dup_tn_rows:
        discs = session.scalars(
            select(Disc).where(
                Disc.type == DiscType.dvd,
                func.lower(Disc.temp_name) == row.name_lower,
            )
        ).all()
        duplicate_temp_names.append({
            "temp_name": discs[0].temp_name if discs else row.name_lower,
            "count": row.cnt,
            "disc_ids": [d.id for d in discs],
            "titles": [_disc_title(d) for d in discs],
        })

    # ── CD: duplicate fingerprints ───────────────────────────────────────────
    dup_cd_rows = session.execute(
        select(Disc.disc_fingerprint, func.count(Disc.id).label("cnt"))
        .where(Disc.type == DiscType.cd, Disc.disc_fingerprint.isnot(None))
        .group_by(Disc.disc_fingerprint)
        .having(func.count(Disc.id) > 1)
    ).all()
    duplicate_cd_discs = []
    for row in dup_cd_rows:
        discs = session.scalars(
            select(Disc).where(
                Disc.disc_fingerprint == row.disc_fingerprint,
                Disc.type == DiscType.cd,
            )
        ).all()
        duplicate_cd_discs.append({
            "fingerprint": row.disc_fingerprint,
            "disc_ids": [d.id for d in discs],
            "titles": [_disc_title(d) for d in discs],
            "statuses": [d.status for d in discs],
        })

    # ── CD: missing WAV files ────────────────────────────────────────────────
    missing_wav_files = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.raw_path.isnot(None),
            Disc.needs_rerip == False,
            (Disc.rip_quality.is_(None) | (Disc.rip_quality != "dirty")),
        )
    ).all():
        disc_dir = store_root / disc.raw_path
        for track in disc.tracks:
            if track.wav_filename is None:
                continue
            if not (disc_dir / track.wav_filename).exists():
                # A WAV deleted after successful FLAC encoding is expected — not an error.
                flac_done = session.scalar(
                    select(EncodeJob.id)
                    .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
                    .where(
                        EncodeJob.track_id == track.id,
                        EncodeJob.status == JobStatus.done,
                        EncodeProfile.tool == "flac",
                    )
                    .limit(1)
                )
                if flac_done is not None:
                    continue
                missing_wav_files.append({
                    "disc_id": disc.id,
                    "title": _disc_title(disc),
                    "track_number": track.track_number,
                    "wav_filename": track.wav_filename,
                    "raw_path": disc.raw_path,
                })

    # ── CD: orphaned raw directories ─────────────────────────────────────────
    all_cd_ids = set(
        session.scalars(select(Disc.id).where(Disc.type == DiscType.cd)).all()
    )
    orphaned_wav_dirs = []
    if cd_raw.exists():
        for entry in sorted(cd_raw.iterdir()):
            if entry.is_dir() and entry.name.isdigit():
                if int(entry.name) not in all_cd_ids:
                    orphaned_wav_dirs.append({
                        "dir_name": entry.name,
                        "path": str(entry.relative_to(store_root)),
                    })

    # ── CD: done/ripped tracks missing wav_filename ──────────────────────────
    tracks_missing_wav_filename = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.status.in_([DiscStatus.ripped, DiscStatus.done]),
            Disc.needs_rerip == False,
            (Disc.rip_quality.is_(None) | (Disc.rip_quality != "dirty")),
        )
    ).all():
        missing = [t for t in disc.tracks if t.wav_filename is None]
        if missing:
            tracks_missing_wav_filename.append({
                "disc_id": disc.id,
                "title": _disc_title(disc),
                "status": disc.status,
                "track_count": len(disc.tracks),
                "missing_count": len(missing),
            })

    # ── CD: stale drive associations ─────────────────────────────────────────
    stale_cd_associations = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.status.in_(_TERMINAL_STATUSES),
            Disc.drive_id.isnot(None),
        )
    ).all():
        drive = disc.drive
        if drive is None or drive.media_present is False or disc.drive_id in _active_drive_ids:
            stale_cd_associations.append({
                "disc_id": disc.id,
                "title": _disc_title(disc),
                "status": disc.status,
                "drive_id": disc.drive_id,
                "drive_label": drive.label if drive else None,
            })

    # ── DVD: missing encode jobs ─────────────────────────────────────────────
    dvd_profiles = session.scalars(
        select(EncodeProfile).where(
            EncodeProfile.media_type == "dvd",
            EncodeProfile.enabled == True,
        )
    ).all()

    missing_dvd_encode_jobs = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.status.in_([DiscStatus.ripped, DiscStatus.done]),
            Disc.raw_path.isnot(None),
        )
    ).all():
        existing_profile_ids = {
            job.profile_id
            for job in session.scalars(
                select(EncodeJob).where(
                    EncodeJob.disc_id == disc.id,
                    EncodeJob.status != JobStatus.error,
                )
            ).all()
        }
        missing = [
            {"id": p.id, "name": p.name}
            for p in dvd_profiles
            if p.id not in existing_profile_ids
        ]
        if missing:
            missing_dvd_encode_jobs.append({
                "disc_id": disc.id,
                "temp_name": _disc_title(disc),
                "missing_profiles": missing,
            })

    # ── CD: missing encode jobs ──────────────────────────────────────────────
    cd_profiles = session.scalars(
        select(EncodeProfile).where(
            EncodeProfile.media_type == "cd",
            EncodeProfile.enabled == True,
        )
    ).all()

    missing_cd_encode_jobs = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.status.in_([DiscStatus.identifying, DiscStatus.ripped, DiscStatus.encoding, DiscStatus.done]),
            Disc.raw_path.isnot(None),
        )
    ).all():
        trackable = [t for t in disc.tracks if t.wav_filename is not None]
        if not trackable:
            continue

        existing_combos = {
            (job.track_id, job.profile_id)
            for job in session.scalars(
                select(EncodeJob).where(
                    EncodeJob.disc_id == disc.id,
                    EncodeJob.status != JobStatus.error,
                )
            ).all()
        }

        missing_profile_ids = set()
        affected_track_ids = set()
        for track in trackable:
            for profile in cd_profiles:
                if (track.id, profile.id) not in existing_combos:
                    missing_profile_ids.add(profile.id)
                    affected_track_ids.add(track.id)

        if missing_profile_ids:
            missing_cd_encode_jobs.append({
                "disc_id": disc.id,
                "temp_name": _disc_title(disc),
                "missing_profiles": [
                    {"id": p.id, "name": p.name}
                    for p in cd_profiles
                    if p.id in missing_profile_ids
                ],
                "affected_tracks": len(affected_track_ids),
            })

    # ── CD: missing artwork (informational — not counted in cd_issues) ──────────
    covers_dir = store_root / "cd_store" / "covers"
    cover_ids: set[int] = set()
    if covers_dir.exists():
        for f in covers_dir.iterdir():
            if f.suffix == ".jpg" and f.stem.isdigit():
                cover_ids.add(int(f.stem))

    missing_artwork = []
    for disc in session.scalars(
        select(Disc).where(
            Disc.type == DiscType.cd,
            Disc.album_title.isnot(None),
        ).order_by(func.lower(Disc.album_title))
    ).all():
        if disc.id not in cover_ids:
            missing_artwork.append({
                "disc_id": disc.id,
                "title": disc.album_title or disc.temp_name or f"Disc #{disc.id}",
                "artist": disc.album_artist,
            })

    # ── Jobs: stuck in running state ─────────────────────────────────────────
    # A job is stuck if the service is offline (heartbeat stale) OR the job's
    # progress hasn't updated in 10+ minutes (and it has been running >10 min).
    _HEARTBEAT_KEY = "service_heartbeat"
    _HEARTBEAT_STALE_SECS = 30      # heartbeat refreshes every 3s; 30s = 10x
    _PROGRESS_STALE_MINS = 10

    hb_setting = session.get(Setting, _HEARTBEAT_KEY)
    service_dead = True  # assume dead if no heartbeat exists
    if hb_setting and hb_setting.value:
        try:
            hb_dt = datetime.fromisoformat(hb_setting.value)
            # Normalise to UTC for comparison
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - hb_dt).total_seconds()
            service_dead = age > _HEARTBEAT_STALE_SECS
        except ValueError:
            service_dead = True

    now_utc = datetime.now(timezone.utc)
    stale_cutoff = now_utc - timedelta(minutes=_PROGRESS_STALE_MINS)

    stuck_running_jobs = []
    for job in session.scalars(
        select(RipJob).where(RipJob.status == JobStatus.running)
    ).all():
        # Determine the last time we heard from this job
        last_progress_dt = job.progress_updated_at or job.started_at
        last_progress_iso = last_progress_dt.isoformat() if last_progress_dt else None

        # Normalise for comparison (DB stores naive UTC)
        if last_progress_dt is not None and last_progress_dt.tzinfo is None:
            last_progress_dt = last_progress_dt.replace(tzinfo=timezone.utc)

        if service_dead:
            stuck_reason = "Service offline (heartbeat stale)"
        elif last_progress_dt is None or last_progress_dt < stale_cutoff:
            # Only flag as stuck if the job has had time to start making progress
            started = job.started_at
            if started is not None and started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if started is None or started < stale_cutoff:
                stuck_reason = f"No progress for >{_PROGRESS_STALE_MINS} min"
            else:
                continue  # started recently, not stuck yet
        else:
            continue  # progress is recent, not stuck

        stuck_running_jobs.append({
            "job_id": job.id,
            "disc_id": job.disc_id,
            "disc_title": _disc_title(job.disc) if job.disc else f"Disc #{job.disc_id}",
            "drive_id": job.drive_id,
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "last_progress": last_progress_iso,
            "stuck_reason": stuck_reason,
        })

    # ── Import: informational counts (not dvd_issues) ────────────────────────
    legacy_dir = store_root / "dvd_store" / "legacy"
    legacy_waiting = sum(1 for _ in legacy_dir.glob("*.iso")) if legacy_dir.exists() else 0

    imported_discs = session.scalar(
        select(func.count(Disc.id)).where(Disc.imported == True)
    ) or 0

    imported_unlinked = session.scalar(
        select(func.count(Disc.id)).where(
            Disc.imported == True,
            Disc.catalog_id.is_(None),
        )
    ) or 0

    # ── Catalog: duplicate entries needing review ─────────────────────────────
    all_catalog = session.scalars(select(Catalog)).all()
    dup_roles = compute_dup_roles(all_catalog)

    # Re-group entries that need review; build one group per normalised key
    from collections import defaultdict
    _needs_review_groups_map: dict[str, list] = defaultdict(list)
    for entry in all_catalog:
        dr = dup_roles.get(entry.id)
        if dr and dr.needs_review:
            key = normalise_catalog_title(entry.title, entry.year)
            _needs_review_groups_map[key].append(entry)

    catalog_dup_needs_review = []
    for key, group_entries in _needs_review_groups_map.items():
        catalog_dup_needs_review.append({
            "group_key": key,
            "entries": [
                {
                    "catalog_id": e.id,
                    "title": e.title,
                    "year": e.year,
                    "collection_number": e.collection_number,
                    "edition": e.edition,
                    "video_standard": e.video_standard,
                    "region_codes": e.region_codes,
                    "role": dup_roles[e.id].role,
                    "link_suffix": dup_roles[e.id].link_suffix,
                }
                for e in sorted(group_entries, key=lambda e: (
                    e.collection_number is None, e.collection_number or 0
                ))
            ],
        })
    catalog_dup_needs_review.sort(key=lambda g: g["group_key"])

    # ── Datastore: stat the datastore filesystem directly ────────────────────
    datastore_storage: dict = {"total_bytes": None, "free_bytes": None}
    try:
        du = shutil.disk_usage(store_root)
        datastore_storage = {"total_bytes": du.total, "free_bytes": du.free}
    except OSError:
        pass

    # ── Rescue: storage stats from ripper-written Settings ───────────────────
    def _setting(key):
        s = session.get(Setting, key)
        return s.value if s else ""

    _env = cfg.get("environment", "dev")
    _fs_total_str = _setting("ripper_rescue_fs_total_bytes")
    _fs_free_str = _setting("ripper_rescue_fs_free_bytes")
    _files_bytes_str = _setting("ripper_rescue_files_bytes")
    _files_disc_str = _setting("ripper_rescue_files_disc_count")
    rescue_storage = {
        "total_bytes": int(_fs_total_str) if _fs_total_str else None,
        "free_bytes": int(_fs_free_str) if _fs_free_str else None,
        "files_total_bytes": int(_files_bytes_str) if _files_bytes_str else None,
        "files_disc_count": int(_files_disc_str) if _files_disc_str else None,
    }

    # ── Rescue: all discs with rescue files (item 8) ─────────────────────────
    rescue_files_with_discs = []
    for rf in session.scalars(
        select(RescueFile).where(RescueFile.env == _env, RescueFile.disc_id.isnot(None))
        .order_by(RescueFile.disc_id)
    ).all():
        rf_disc = session.get(Disc, rf.disc_id)
        if rf_disc is None:
            continue
        # Find the most recent completed run for this disc (any action).
        last_run = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == rf.disc_id,
                RescueRun.status.in_(["done", "failed", "cancelled", "interrupted"]),
            )
            .order_by(RescueRun.completed_at.desc())
            .limit(1)
        ).first()
        # Check if a run is currently active (don't allow clear while active).
        active_run = session.scalar(
            select(RescueRun.id).where(
                RescueRun.disc_id == rf.disc_id,
                RescueRun.status.in_(["pending", "running"]),
            )
        )
        # Most-recent uncleared ddrescue run — drives the "Rescue image" column.
        ddrescue_run = session.scalar(
            select(RescueRun)
            .where(
                RescueRun.disc_id == rf.disc_id,
                RescueRun.action == "ddrescue",
                RescueRun.cleared_at.is_(None),
            )
            .order_by(RescueRun.created_at.desc())
            .limit(1)
        )
        rescue_run_summary = None
        if ddrescue_run:
            rescue_run_summary = {
                "is_running": ddrescue_run.status in ("pending", "running"),
                "unreadable_bytes": ddrescue_run.ddrescue_unreadable_bytes,
                "main_title_unreadable_bytes": ddrescue_run.main_title_unreadable_bytes,
            }
        # Drive numbers tried: distinct drive labels from uncleared ddrescue runs,
        # same source as the Rescue tab's drive pills.
        _drive_label_rows = session.scalars(
            select(RescueRun.drive_label)
            .where(
                RescueRun.disc_id == rf.disc_id,
                RescueRun.action == "ddrescue",
                RescueRun.status.in_(["done", "failed", "cancelled", "running", "pending"]),
                RescueRun.drive_label.isnot(None),
                RescueRun.cleared_at.is_(None),
            )
            .distinct()
        ).all()
        _drive_nums = set()
        for _lbl in _drive_label_rows:
            _m = re.search(r"(\d+)\s*$", _lbl)
            if _m:
                _drive_nums.add(int(_m.group(1)))
        rescue_drives = "".join(str(n) for n in sorted(_drive_nums)) or None
        # Last finished rip job outcome — used for Quality label even when
        # disc.status is not "error" (e.g. stuck at "queued" after a failure).
        _last_rip_job = session.scalars(
            select(RipJob)
            .where(
                RipJob.disc_id == rf.disc_id,
                RipJob.status.in_([JobStatus.done, JobStatus.error]),
            )
            .order_by(RipJob.created_at.desc())
            .limit(1)
        ).first()
        rescue_files_with_discs.append({
            "rf_id": rf.id,
            "disc_id": rf.disc_id,
            "disc_title": _disc_title(rf_disc),
            "disc_rip_method": rf_disc.rip_method,
            "disc_quality": rf_disc.rip_quality,
            "disc_status": rf_disc.status,
            "last_rip_outcome": _last_rip_job.outcome if _last_rip_job else None,
            "total_bytes": rf.total_bytes,
            "image_bytes": rf.image_bytes,
            "folder": rf.folder,
            "last_run_at": last_run.completed_at.isoformat() if last_run and last_run.completed_at else None,
            "last_run_action": last_run.action if last_run else None,
            "last_run_status": last_run.status if last_run else None,
            "run_in_progress": active_run is not None,
            "rescue_run_summary": rescue_run_summary,
            "rescue_drives": rescue_drives,
        })

    # ── Rescue: orphaned folders and stale rescue files ──────────────────────
    rescue_orphaned_folders = []
    rescue_stale_files = []
    for rf in session.scalars(
        select(RescueFile).where(RescueFile.env == _env)
    ).all():
        if rf.disc_id is None:
            rescue_orphaned_folders.append({
                "id": rf.id,
                "folder": rf.folder,
                "image_bytes": rf.image_bytes,
                "total_bytes": rf.total_bytes,
            })
        else:
            disc = session.get(Disc, rf.disc_id)
            if disc is None:
                continue
            # Stale when:
            #   (a) clean rip from any method — rescue no longer needed.
            #   (b) rip_method==ddrescue AND no ddrescue run started after the
            #       Make ISO & Replace (i.e. no new rescue work since installation).
            # Failed discs (status==error) are NOT stale — rescue is in progress.
            stale = False
            if disc.rip_quality == "clean":
                stale = True
            elif disc.rip_method == "ddrescue":
                stale = _rescued_disc_is_stale(session, disc)
            if stale:
                rescue_stale_files.append({
                    "rf_id": rf.id,
                    "disc_id": disc.id,
                    "disc_title": _disc_title(disc),
                    "disc_rip_method": disc.rip_method,
                    "disc_quality": disc.rip_quality,
                    "disc_status": disc.status,
                    "image_bytes": rf.image_bytes,
                    "total_bytes": rf.total_bytes,
                })

    # ── Summary ──────────────────────────────────────────────────────────────
    dvd_issues = (
        len(possible_duplicates) + len(legacy_fingerprints)
        + len(duplicate_dvd_discs) + len(missing_iso_files) + len(orphaned_iso_dirs)
        + len(empty_failed_raw_dirs)
        + len(null_raw_path) + len(stale_dvd_associations)
        + len(missing_dvd_encode_jobs) + len(duplicate_temp_names)
    )
    cd_issues = (
        len(duplicate_cd_discs) + len(missing_wav_files) + len(orphaned_wav_dirs)
        + len(stale_cd_associations) + len(tracks_missing_wav_filename)
        + len(missing_cd_encode_jobs)
    )
    job_issues = len(stuck_running_jobs)
    missing_encode_jobs = len(missing_dvd_encode_jobs) + len(missing_cd_encode_jobs)
    catalog_issues = len(catalog_dup_needs_review)
    rescue_issues = len(rescue_orphaned_folders) + len(rescue_stale_files)

    return jsonify({
        "dvd": {
            "possible_duplicates": possible_duplicates,
            "legacy_fingerprints": legacy_fingerprints,
            "duplicate_discs": duplicate_dvd_discs,
            "missing_iso_files": missing_iso_files,
            "orphaned_iso_dirs": orphaned_iso_dirs,
            "empty_failed_raw_dirs": empty_failed_raw_dirs,
            "null_raw_path": null_raw_path,
            "stale_drive_associations": stale_dvd_associations,
            "missing_encode_jobs": missing_dvd_encode_jobs,
            "duplicate_temp_names": duplicate_temp_names,
        },
        "cd": {
            "duplicate_discs": duplicate_cd_discs,
            "missing_wav_files": missing_wav_files,
            "orphaned_wav_dirs": orphaned_wav_dirs,
            "stale_drive_associations": stale_cd_associations,
            "tracks_missing_wav_filename": tracks_missing_wav_filename,
            "missing_encode_jobs": missing_cd_encode_jobs,
            "missing_artwork": missing_artwork,
        },
        "jobs": {
            "stuck_running_jobs": stuck_running_jobs,
        },
        "catalog": {
            "duplicate_needs_review": catalog_dup_needs_review,
        },
        "import": {
            "legacy_waiting": legacy_waiting,
            "imported_discs": imported_discs,
            "imported_unlinked": imported_unlinked,
        },
        "rescue": {
            "orphaned_folders": rescue_orphaned_folders,
            "stale_files": rescue_stale_files,
            "storage": rescue_storage,
            "files_with_discs": rescue_files_with_discs,
        },
        "datastore": {
            "storage": datastore_storage,
        },
        "summary": {
            "total_issues": dvd_issues + cd_issues + job_issues + catalog_issues + rescue_issues,
            "dvd_issues": dvd_issues,
            "cd_issues": cd_issues,
            "job_issues": job_issues,
            "catalog_issues": catalog_issues,
            "rescue_issues": rescue_issues,
            "missing_encode_jobs": missing_encode_jobs,
        },
    })
