"""
Rescue tab API.

Available in both prod and dev; each environment uses its own drives, DB,
and rescue_dir.

Log serving uses only the DB run.log tail — no log file I/O on the API host.
Ripper-side state (rescue_dir path, free space, img present) is read from
Settings written by rescue_worker._update_rescue_settings each poll.
"""

import logging

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select

from common.models import Disc, DiscStatus, Drive, JobStatus, RescueFile, RescueRun, RipJob, Setting, naive_utcnow

logger = logging.getLogger(__name__)

rescue_bp = Blueprint("rescue", __name__)


def _get_active_drives(session, env: str):
    """Return all active drives for the given environment (ordered by id)."""
    return session.scalars(
        select(Drive)
        .where(Drive.env == env, Drive.active.is_(True))
        .order_by(Drive.id)
    ).all()


def _disc_in_drive(session, drive_id: int):
    """Return the Disc row currently associated with the given drive, if any."""
    return session.scalars(
        select(Disc)
        .where(Disc.drive_id == drive_id)
        .order_by(Disc.created_at.desc())
        .limit(1)
    ).first()


def _drive_disc_pairs(session, env: str):
    """Return (all_drives, pairs) where pairs = [(drive, disc), ...] for drives
    that have a disc.  Drives without a disc are absent from pairs.
    """
    drives = _get_active_drives(session, env)
    pairs = [(d, _disc_in_drive(session, d.id)) for d in drives]
    occupied = [(d, disc) for d, disc in pairs if disc is not None]
    return drives, occupied


def _disc_eligible(disc, last_rip_job=None) -> bool:
    """True if the disc's current rip result makes rescue worthwhile.

    Eligibility is based on what actually happened to the disc, not on its
    current workflow status.  A disc that is 'queued' for a re-rip because
    ripping is stopped is still eligible if its last rip was bad.
    """
    # Rip quality is the definitive signal when present.
    if disc.rip_quality in ("dirty", "rescued"):
        return True
    # Terminal states where no usable rip exists.
    if disc.status == DiscStatus.error:
        return True
    if disc.status == DiscStatus.cancelled:
        return True
    # Last completed job was dirty or failed (covers cases where rip_quality
    # may not yet have been written, e.g. after a failed MakeMKV run).
    if last_rip_job and last_rip_job.outcome in ("dirty", "failed"):
        return True
    return False


def _last_completed_rip_job(session, disc_id: int):
    return session.scalars(
        select(RipJob)
        .where(
            RipJob.disc_id == disc_id,
            RipJob.status.in_([JobStatus.done, JobStatus.error]),
        )
        .order_by(RipJob.created_at.desc())
        .limit(1)
    ).first()


def _active_rescue_count(session, env: str) -> int:
    return session.scalar(
        select(func.count(RescueRun.id)).where(
            RescueRun.status.in_(["pending", "running"]),
            RescueRun.env == env,
        )
    ) or 0



@rescue_bp.route("/status", methods=["GET"])
def rescue_status():
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")

    Session = current_app.config["DB_SESSION"]
    session = Session()

    # Read ripper-reported state from Settings (written by rescue_worker each poll).
    def _setting(key):
        s = session.get(Setting, key)
        return s.value if s else ""

    rescue_dir = _setting("ripper_rescue_dir") or None
    free_gb_str = _setting("ripper_rescue_free_gb")
    free_gb = float(free_gb_str) if free_gb_str else None
    img_exists = bool(_setting("ripper_rescue_img"))
    img_bytes_str = _setting("ripper_rescue_img_bytes")
    rescue_img_bytes = int(img_bytes_str) if img_bytes_str else None

    _fs_total_str = _setting("ripper_rescue_fs_total_bytes")
    _fs_free_str = _setting("ripper_rescue_fs_free_bytes")
    _files_bytes_str = _setting("ripper_rescue_files_bytes")
    _files_disc_str = _setting("ripper_rescue_files_disc_count")
    rescue_dir_total_bytes = int(_fs_total_str) if _fs_total_str else None
    rescue_dir_free_bytes = int(_fs_free_str) if _fs_free_str else None
    rescue_files_total_bytes = int(_files_bytes_str) if _files_bytes_str else None
    rescue_files_disc_count = int(_files_disc_str) if _files_disc_str else None

    # --- Eligibility checks in priority order (no early returns) ---
    eligible = False
    eligibility_reason = None
    disc = None
    rescue_drive = None

    # 0. Ripper must have rescue_dir configured and accessible.
    if not rescue_dir:
        eligibility_reason = (
            f"storage.rescue_dir not configured on ripper — "
            f"set it in {env}.yaml on rimmer "
            f"(e.g. /projects/dvd_rescue_work/{env})"
        )

    # 1. Ripping must be stopped first.
    ripping_setting = session.get(Setting, "ripping_enabled")
    ripping_enabled = ripping_setting.value == "true" if ripping_setting else False
    if ripping_enabled and eligibility_reason is None:
        eligibility_reason = "Stop ripping first to start a rescue session."

    # 2–3. Find which drives have discs.
    all_drives, occupied = _drive_disc_pairs(session, env)
    if eligibility_reason is None:
        if len(occupied) > 1:
            eligibility_reason = "Multiple drives have discs — eject all but one."
        elif len(occupied) == 0:
            eligibility_reason = "No disc in any drive."
        else:
            rescue_drive, disc = occupied[0]

    # 4. Disc must be fingerprinted (happens on first poll after insertion).
    if eligibility_reason is None and not disc.disc_fingerprint:
        eligibility_reason = "Disc not yet fingerprinted — wait for the next poll."

    # 5. Disc must be rescue-eligible (Failed / Not ripped / Dirty / Rescued).
    # Fetch the last completed rip job now so _disc_eligible can inspect it.
    # A disc that is 'queued' for a re-rip while ripping is stopped is still
    # eligible if its last completed rip was dirty or failed.
    last_rip_for_eligibility = _last_completed_rip_job(session, disc.id) if disc else None
    if eligibility_reason is None:
        if _disc_eligible(disc, last_rip_for_eligibility):
            eligible = True
        else:
            eligibility_reason = "Disc in drive is already clean — no rescue needed."

    # --- Active rescue run (fetched regardless of eligibility) ---
    # While a run is pending/running the tab stays enabled so the user can
    # always watch progress and cancel.
    #
    # If eligibility checks failed before disc was resolved, look up the most
    # recent run for any disc in any occupied drive in this env.
    if disc is None and occupied:
        disc = occupied[0][1]

    current_run = None
    if disc:
        run = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.status.in_(["pending", "running"]),
            )
            .order_by(RescueRun.created_at.desc())
            .limit(1)
        ).first()
        if run is None:
            run = session.scalars(
                select(RescueRun)
                .where(
                    RescueRun.disc_id == disc.id,
                    RescueRun.cleared_at.is_(None),
                )
                .order_by(RescueRun.created_at.desc())
                .limit(1)
            ).first()
        if run:
            current_run = {
                "id": run.id,
                "action": run.action,
                "status": run.status,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "completed_at": run.completed_at.isoformat() if run.completed_at else None,
                "iso_path": run.iso_path,
                "fingerprint_mismatch": run.fingerprint_mismatch,
                "output_bytes": run.output_bytes,
                "log": run.log or "",
                "cancel_requested": run.cancel_requested,
                "ddrescue_unreadable_bytes": run.ddrescue_unreadable_bytes,
                "main_title_unreadable_bytes": run.main_title_unreadable_bytes,
                "mapfile_total_bytes": run.mapfile_total_bytes,
                "mapfile_rescued_bytes": run.mapfile_rescued_bytes,
                "mapfile_bad_bytes": run.mapfile_bad_bytes,
                "mapfile_untried_bytes": run.mapfile_untried_bytes,
                "mapfile_phase": run.mapfile_phase,
                "mapfile_status_char": run.mapfile_status_char,
                "mapfile_updated_at": run.mapfile_updated_at.isoformat() if run.mapfile_updated_at else None,
                "mapfile_rescued_at": run.mapfile_rescued_at.isoformat() if run.mapfile_rescued_at else None,
                "rescued_bytes_start": run.rescued_bytes_start,
            }

    run_active = current_run is not None and current_run["status"] in ("pending", "running")
    enabled = eligible or run_active

    disc_data = None
    existing_rip_unreadable_bytes = None
    existing_main_title_unreadable_bytes = None
    existing_rip_method = None
    installed_rescue_unreadable_bytes = None
    installed_rescue_main_title_unreadable_bytes = None
    if disc:
        # Installed rip job: use installed_rip_job_id if set; fall back to
        # most-recent completed job for pre-backfill discs with dirty/clean quality.
        installed_rip = None
        if disc.installed_rip_job_id:
            installed_rip = session.get(RipJob, disc.installed_rip_job_id)
        if installed_rip is None and disc.rip_quality in ("dirty", "clean"):
            installed_rip = _last_completed_rip_job(session, disc.id)

        existing_rip_unreadable_bytes = installed_rip.unreadable_bytes if installed_rip else None
        if installed_rip:
            if installed_rip.dvdbackup_outcome not in (None, "not_run"):
                existing_rip_method = "dvdbackup"
            elif installed_rip.makemkv_outcome not in (None, "not_run"):
                existing_rip_method = "makemkv"
            else:
                existing_rip_method = disc.rip_method  # fall back to disc-level method
        else:
            existing_rip_method = None

        # For rescued discs, find the ddrescue run that produced the installed ISO
        # (same logic as _should_replace in job_starter). Used by the UI
        # to compare the current rescue image against what's already installed, not
        # the original pipeline rip.
        installed_rescue_main_title_unreadable_bytes = None
        if disc.rip_quality == "rescued":
            make_iso_run = session.scalars(
                select(RescueRun)
                .where(
                    RescueRun.disc_id == disc.id,
                    RescueRun.action == "make_iso_and_replace",
                    RescueRun.status == "done",
                )
                .order_by(RescueRun.created_at.desc())
                .limit(1)
            ).first()
            if make_iso_run:
                _ddr = session.scalars(
                    select(RescueRun)
                    .where(
                        RescueRun.disc_id == disc.id,
                        RescueRun.action == "ddrescue",
                        RescueRun.ddrescue_unreadable_bytes.isnot(None),
                        RescueRun.created_at < make_iso_run.created_at,
                    )
                    .order_by(RescueRun.created_at.desc())
                    .limit(1)
                ).first()
                if _ddr:
                    installed_rescue_unreadable_bytes = _ddr.ddrescue_unreadable_bytes
                    # Main-title: prefer ddrescue run; fall back to make_iso run.
                    installed_rescue_main_title_unreadable_bytes = (
                        _ddr.main_title_unreadable_bytes
                        if _ddr.main_title_unreadable_bytes is not None
                        else make_iso_run.main_title_unreadable_bytes
                    )

        existing_main_title_unreadable_bytes = installed_rip.main_title_unreadable_bytes if installed_rip else None
        disc_data = {
            "id": disc.id,
            "temp_name": disc.temp_name,
            "disc_fingerprint": disc.disc_fingerprint,
            "rip_quality": disc.rip_quality,
            "error_message": disc.error_message,
            "status": disc.status.value,
            "unreadable_bytes": existing_rip_unreadable_bytes,
            "rip_method": existing_rip_method,
            "main_title_unreadable_bytes": existing_main_title_unreadable_bytes,
        }

    # Drive history: per-drive most-recent ddrescue run with unreadable_bytes.
    drive_history = []
    if disc:
        drive_runs = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.action == "ddrescue",
                RescueRun.status.in_(["done", "failed", "cancelled", "running", "pending"]),
                RescueRun.drive_label.isnot(None),
                RescueRun.cleared_at.is_(None),
            )
            .order_by(RescueRun.created_at.asc())
        ).all()
        seen_labels = {}
        for r in drive_runs:
            seen_labels[r.drive_label] = r
        current_label = rescue_drive.label if rescue_drive else None
        for label, r in seen_labels.items():
            recovered = (
                r.mapfile_rescued_bytes - r.rescued_bytes_start
                if r.mapfile_rescued_bytes is not None and r.rescued_bytes_start is not None
                else None
            )
            drive_history.append({
                "drive_label": label,
                "run_date": r.completed_at.strftime("%d %b") if r.completed_at else None,
                "unreadable_bytes": r.ddrescue_unreadable_bytes,
                "recovered_this_run": recovered,
                "run_status": r.status,
                "is_current_drive": label == current_label,
                "is_running": r.status in ("running", "pending"),
            })

    untried_drives = [
        d.label for d in all_drives
        if d.label not in {h["drive_label"] for h in drive_history}
        and (rescue_drive is None or d.id != rescue_drive.id)
    ]

    # Best rescue result for this disc: minimum unreadable bytes across all
    # completed ddrescue/retry runs.  Used by the frontend to decide whether
    # Make ISO & Replace can be enabled (rescue must beat the existing rip).
    rescue_unreadable_bytes = None
    rescue_main_title_unreadable_bytes = None
    rescue_latest_ddrescue = None
    _TERMINAL_STATUSES = ["done", "cancelled", "failed", "interrupted"]
    if disc:
        # Include all terminal runs (not just done) so cancelled/partial rescues
        # contribute to the best-result figure.
        terminal_rescue_runs = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.action == "ddrescue",
                RescueRun.status.in_(_TERMINAL_STATUSES),
                RescueRun.ddrescue_unreadable_bytes.isnot(None),
                RescueRun.cleared_at.is_(None),
            )
        ).all()
        if terminal_rescue_runs:
            rescue_unreadable_bytes = min(
                r.ddrescue_unreadable_bytes for r in terminal_rescue_runs
            )
            # Main-title figure from the best run; fall back to installed rescue for rescued discs.
            best_run = min(terminal_rescue_runs, key=lambda r: r.ddrescue_unreadable_bytes)
            rescue_main_title_unreadable_bytes = best_run.main_title_unreadable_bytes
            if rescue_main_title_unreadable_bytes is None and disc.rip_quality == "rescued":
                rescue_main_title_unreadable_bytes = installed_rescue_main_title_unreadable_bytes
        elif disc.rip_quality == "rescued":
            # No non-cleared rescue runs (all files cleared after make_iso); expose the
            # installed rescue figures so the UI can still show a summary panel.
            rescue_main_title_unreadable_bytes = installed_rescue_main_title_unreadable_bytes

        # Most recent non-cleared ddrescue run (regardless of status) with mapfile data,
        # for the rescue-state summary panel when current_run is make_iso_and_replace.
        _latest_ddr = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.action == "ddrescue",
                RescueRun.cleared_at.is_(None),
            )
            .order_by(RescueRun.created_at.desc())
            .limit(1)
        ).first()
        if _latest_ddr:
            rescue_latest_ddrescue = {
                "id": _latest_ddr.id,
                "status": _latest_ddr.status,
                "ddrescue_unreadable_bytes": _latest_ddr.ddrescue_unreadable_bytes,
                "main_title_unreadable_bytes": _latest_ddr.main_title_unreadable_bytes,
                "mapfile_total_bytes": _latest_ddr.mapfile_total_bytes,
                "mapfile_rescued_bytes": _latest_ddr.mapfile_rescued_bytes,
                "mapfile_bad_bytes": _latest_ddr.mapfile_bad_bytes,
                "mapfile_untried_bytes": _latest_ddr.mapfile_untried_bytes,
                "mapfile_phase": _latest_ddr.mapfile_phase,
                "mapfile_status_char": _latest_ddr.mapfile_status_char,
                "completed_at": _latest_ddr.completed_at.isoformat() if _latest_ddr.completed_at else None,
            }

    # Orphaned rescue folders: folders on disk with no matching disc in DB.
    orphans = [
        {"id": rf.id, "folder": rf.folder, "total_bytes": rf.total_bytes}
        for rf in session.scalars(
            select(RescueFile).where(RescueFile.disc_id.is_(None), RescueFile.env == env)
        )
    ]

    # True when this disc has a rescue work folder on disk (tracked in rescue_files
    # table by the reconcile task — same source as the Audit tab and catalogue
    # "Clear rescue files" button).  False when no rescue has been attempted yet
    # (no work folder) or after files have been fully cleared.
    has_rescue_files = bool(
        disc and session.scalars(
            select(RescueFile).where(RescueFile.disc_id == disc.id)
        ).first()
    )

    # Best available estimate of the disc's total size (for the low-space warning).
    # Priority: (1) mapfile_total_bytes from any prior ddrescue run; (2) size of
    # the existing raw ISO on disk; (3) 8.5 GB (dual-layer DVD maximum).
    # Always set when disc is present so the warning fires on the very first rescue.
    _DVD_MAX_BYTES = 8_543_666_176  # 8.5 GB dual-layer DVD
    rescue_disc_total_bytes = None
    if disc:
        size_run = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.action == "ddrescue",
                RescueRun.mapfile_total_bytes.isnot(None),
            )
            .order_by(RescueRun.created_at.desc())
            .limit(1)
        ).first()
        if size_run:
            rescue_disc_total_bytes = size_run.mapfile_total_bytes

    # True when the disc has a raw_path in the DB but no ISO file on disk
    # (e.g. the ISO was deleted manually). Make ISO & Replace must be enabled
    # in this case so the disc can be rebuilt from the kept ddrescue image,
    # even if the rescue quality figure isn't an improvement.
    disc_iso_missing = False
    if disc and disc.raw_path:
        from pathlib import Path as _Path
        cfg_app = current_app.config.get("DISCRIPPER_CFG") or {}
        datastore_root = cfg_app.get("storage", {}).get("datastore_root", "")
        if datastore_root:
            raw_dir = _Path(datastore_root) / disc.raw_path
            iso_files = list(raw_dir.glob("*.iso")) if raw_dir.is_dir() else []
            disc_iso_missing = not iso_files
            # Fallback disc size from ISO if ddrescue hasn't run yet.
            if rescue_disc_total_bytes is None and iso_files:
                try:
                    rescue_disc_total_bytes = iso_files[0].stat().st_size
                except OSError:
                    pass

    # Last fallback: 8.5 GB when disc is present but size is still unknown.
    if disc and rescue_disc_total_bytes is None:
        rescue_disc_total_bytes = _DVD_MAX_BYTES

    return jsonify({
        "enabled": enabled,
        "reason": eligibility_reason,
        "disc": disc_data,
        "current_run": current_run,
        "img_exists": img_exists,
        "rescue_img_bytes": rescue_img_bytes,
        "rescue_dir": rescue_dir,
        "rescue_dir_free_gb": free_gb,
        "rescue_dir_total_bytes": rescue_dir_total_bytes,
        "rescue_dir_free_bytes": rescue_dir_free_bytes,
        "rescue_files_total_bytes": rescue_files_total_bytes,
        "rescue_files_disc_count": rescue_files_disc_count,
        "rescue_disc_total_bytes": rescue_disc_total_bytes,
        "active_rescue_count": _active_rescue_count(session, env),
        "drive_history": drive_history,
        "untried_drives": untried_drives,
        "current_drive_label": rescue_drive.label if rescue_drive else None,
        "existing_rip_unreadable_bytes": existing_rip_unreadable_bytes,
        "existing_main_title_unreadable_bytes": existing_main_title_unreadable_bytes,
        "existing_rip_method": existing_rip_method,
        "installed_rescue_unreadable_bytes": installed_rescue_unreadable_bytes,
        "installed_rescue_main_title_unreadable_bytes": installed_rescue_main_title_unreadable_bytes,
        "rescue_unreadable_bytes": rescue_unreadable_bytes,
        "rescue_main_title_unreadable_bytes": rescue_main_title_unreadable_bytes,
        "rescue_latest_ddrescue": rescue_latest_ddrescue,
        "disc_iso_missing": disc_iso_missing,
        "has_rescue_files": has_rescue_files,
        "orphans": orphans,
    })


@rescue_bp.route("/log", methods=["GET"])
def rescue_log():
    """Serve the full rendered run log from the DB.

    The ripper applies VT100 terminal emulation (_apply_vt100) before
    storing in run.log, collapsing ddrescue's cursor-up status updates into
    a single current state.  The API always returns the full rendered log
    with reset=True so the client replaces its display on each poll.
    Legacy raw logs (ESC bytes present from old rippers) are rendered
    on-the-fly for backward compatibility.
    """
    from ripper_service.rescue_worker import _apply_vt100

    Session = current_app.config["DB_SESSION"]
    session = Session()

    run_id_str = request.args.get("run_id")
    try:
        run_id = int(run_id_str)
    except (TypeError, ValueError):
        return jsonify({"error": "run_id must be an integer"}), 400

    run = session.get(RescueRun, run_id)
    if run is None:
        return jsonify({"error": f"rescue run {run_id} not found"}), 404

    done = run.status not in ("pending", "running")
    raw = run.log or ""
    # Render on-the-fly if the stored log still contains raw ESC sequences
    # (produced by an older ripper that did not apply _apply_vt100 on write).
    text = _apply_vt100(raw) if '\x1b' in raw else raw
    return jsonify({
        "text": text,
        "offset": 0,
        "reset": True,
        "done": done,
    })


@rescue_bp.route("/start", methods=["POST"])
def rescue_start():
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")

    Session = current_app.config["DB_SESSION"]
    session = Session()

    body = request.get_json(silent=True) or {}
    action = body.get("action")
    valid_actions = ("ddrescue", "make_iso_and_replace", "clear_files")
    if action not in valid_actions:
        return jsonify({"error": f"action must be one of {valid_actions}"}), 400

    _, occupied = _drive_disc_pairs(session, env)
    if len(occupied) == 0:
        return jsonify({"error": "No disc in any drive"}), 400
    if len(occupied) > 1:
        return jsonify({"error": "Multiple drives have discs — eject all but one"}), 400
    rescue_drive, disc = occupied[0]

    if _active_rescue_count(session, env) > 0:
        return jsonify({"error": "A rescue run is already in progress"}), 409

    run = RescueRun(
        disc_id=disc.id,
        drive_label=rescue_drive.label,
        action=action,
        status="pending",
        env=env,
        created_at=naive_utcnow(),
    )
    session.add(run)
    session.commit()
    logger.info("Rescue run %s queued (action=%s, disc=%s, env=%s)", run.id, action, disc.id, env)
    return jsonify({"run_id": run.id, "status": "pending"}), 201


@rescue_bp.route("/<int:run_id>/cancel", methods=["POST"])
def rescue_cancel(run_id: int):

    Session = current_app.config["DB_SESSION"]
    session = Session()

    run = session.get(RescueRun, run_id)
    if run is None:
        return jsonify({"error": f"run {run_id} not found"}), 404
    if run.status not in ("pending", "running"):
        return jsonify({"error": f"run is {run.status}, not cancellable"}), 409

    run.cancel_requested = True
    if run.status == "pending":
        run.status = "cancelled"
        run.completed_at = naive_utcnow()
    session.commit()
    return jsonify({"run_id": run_id, "cancel_requested": True})


@rescue_bp.route("/files", methods=["DELETE"])
def rescue_clear_files():
    """Enqueue a clear_files rescue run on the ripper.

    The ripper deletes the per-disc work folder and logs what it removed.
    Returns 409 while another run is pending/running.
    """
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")

    Session = current_app.config["DB_SESSION"]
    session = Session()

    _, occupied = _drive_disc_pairs(session, env)
    if len(occupied) == 0:
        return jsonify({"error": "No disc in any drive"}), 400
    rescue_drive, disc = occupied[0]

    if _active_rescue_count(session, env) > 0:
        return jsonify({"error": "Cannot clear files while a rescue run is active"}), 409

    run = RescueRun(
        disc_id=disc.id,
        drive_label=rescue_drive.label,
        action="clear_files",
        status="pending",
        env=env,
        created_at=naive_utcnow(),
    )
    session.add(run)
    session.commit()
    logger.info("Rescue clear_files run %s queued (disc=%s, env=%s)", run.id, disc.id, env)
    return jsonify({"run_id": run.id, "status": "pending"}), 202


@rescue_bp.route("/disc/<int:disc_id>/clear", methods=["POST"])
def rescue_clear_for_disc(disc_id: int):
    """Queue a clear_files run for a disc without requiring it to be in a drive.

    Used by the DVD Catalogue "Clear rescue files" button.
    Refused while a rescue run for this disc is pending or running.
    """
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    rf = session.scalars(select(RescueFile).where(RescueFile.disc_id == disc_id)).first()
    if rf is None:
        return jsonify({"error": "No rescue files tracked for this disc"}), 404

    active = session.scalar(
        select(func.count(RescueRun.id)).where(
            RescueRun.disc_id == disc_id,
            RescueRun.status.in_(["pending", "running"]),
        )
    )
    if active:
        return jsonify({"error": "A rescue run for this disc is already in progress"}), 409

    run = RescueRun(
        disc_id=disc_id,
        drive_label=None,
        action="clear_files",
        status="pending",
        env=env,
        created_at=naive_utcnow(),
    )
    session.add(run)
    session.commit()
    logger.info("Rescue clear queued for disc %s (run %s, env=%s)", disc_id, run.id, env)
    return jsonify({"run_id": run.id, "status": "pending"}), 202


@rescue_bp.route("/orphan/<int:rf_id>/clear", methods=["POST"])
def rescue_clear_orphan(rf_id: int):
    """Queue a clear_files run for an orphaned rescue folder (disc_id NULL)."""
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")
    Session = current_app.config["DB_SESSION"]
    session = Session()

    rf = session.get(RescueFile, rf_id)
    if rf is None or rf.disc_id is not None:
        return jsonify({"error": "Orphan rescue file not found"}), 404

    active = session.scalar(
        select(func.count(RescueRun.id)).where(
            RescueRun.target_folder == rf.folder,
            RescueRun.status.in_(["pending", "running"]),
        )
    )
    if active:
        return jsonify({"error": "A clear run for this folder is already in progress"}), 409

    run = RescueRun(
        disc_id=None,
        drive_label=None,
        action="clear_files",
        status="pending",
        target_folder=rf.folder,
        env=env,
        created_at=naive_utcnow(),
    )
    session.add(run)
    session.commit()
    logger.info("Rescue orphan clear queued (folder=%s, run %s, env=%s)", rf.folder, run.id, env)
    return jsonify({"run_id": run.id, "status": "pending"}), 202


@rescue_bp.route("/clear-all", methods=["POST"])
def rescue_clear_all():
    """Queue clear_files runs for every disc with rescue files (skips any with
    an active run).  Returns the list of queued run_ids.
    Refused if any disc has an active run."""
    cfg = current_app.config["DISCRIPPER_CFG"]
    env = cfg.get("environment", "dev")
    Session = current_app.config["DB_SESSION"]
    session = Session()

    rescue_files = session.scalars(
        select(RescueFile).where(RescueFile.env == env, RescueFile.disc_id.isnot(None))
    ).all()
    if not rescue_files:
        return jsonify({"queued": [], "skipped": []}), 200

    queued = []
    skipped = []
    for rf in rescue_files:
        active = session.scalar(
            select(func.count(RescueRun.id)).where(
                RescueRun.disc_id == rf.disc_id,
                RescueRun.status.in_(["pending", "running"]),
            )
        )
        if active:
            skipped.append(rf.disc_id)
            continue
        run = RescueRun(
            disc_id=rf.disc_id,
            drive_label=None,
            action="clear_files",
            status="pending",
            env=env,
            created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()
        queued.append({"disc_id": rf.disc_id, "run_id": run.id})
    session.commit()
    logger.info("Rescue clear-all: queued %d, skipped %d (env=%s)", len(queued), len(skipped), env)
    return jsonify({"queued": queued, "skipped": skipped}), 202
