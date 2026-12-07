"""
Rescue tab API (dev-only).

All endpoints return 403 when env != "dev".

Log serving uses only the DB run.log tail — no log file I/O on the API host.
Ripper-side state (rescue_dir path, free space, img present) is read from
Settings written by rescue_worker._update_rescue_settings each poll.
"""

import logging
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select

from common.models import Disc, Drive, JobStatus, RescueRun, RipJob, Setting, naive_utcnow

logger = logging.getLogger(__name__)

rescue_bp = Blueprint("rescue", __name__)


def _require_dev():
    cfg = current_app.config["DISCRIPPER_CFG"]
    if cfg.get("environment") != "dev":
        return jsonify({"error": "Rescue features are dev-only"}), 403
    return None


def _get_rescue_drive(session):
    """Return the first active Drive with env='dev' (lowest id), or None.

    Uses the drives table rather than cfg['drives'] so the API machine
    (which runs with drives=[] in its own config) resolves the same drive
    row that the ripper machine seeded.
    """
    return session.scalar(
        select(Drive)
        .where(Drive.env == "dev", Drive.active.is_(True))
        .order_by(Drive.id)
        .limit(1)
    )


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


def _disc_in_drive(session, drive_id: int):
    """Return the Disc row currently associated with the given drive, if any."""
    return session.scalars(
        select(Disc)
        .where(Disc.drive_id == drive_id)
        .order_by(Disc.created_at.desc())
        .limit(1)
    ).first()


def _active_rescue_count(session) -> int:
    return session.scalar(
        select(func.count(RescueRun.id)).where(
            RescueRun.status.in_(["pending", "running"])
        )
    ) or 0



@rescue_bp.route("/status", methods=["GET"])
def rescue_status():
    denied = _require_dev()
    if denied:
        return denied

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

    # --- Eligibility checks in priority order (no early returns) ---
    eligible = False
    eligibility_reason = None

    # 0. Ripper must have rescue_dir configured and accessible.
    if not rescue_dir:
        eligibility_reason = "storage.rescue_dir not configured on ripper — set it in dev.yaml on rimmer"

    # 1. Ripping must be stopped first.
    ripping_setting = session.get(Setting, "ripping_enabled")
    ripping_enabled = ripping_setting.value == "true" if ripping_setting else False
    if ripping_enabled:
        eligibility_reason = "Start a rescue session by stopping ripping first."

    # 2. Dev rescue drive must exist in the drives table.
    rescue_drive = _get_rescue_drive(session)
    if eligibility_reason is None and rescue_drive is None:
        eligibility_reason = "No rescue drive configured."

    # 3. A disc must be present in the rescue drive.
    disc = _disc_in_drive(session, rescue_drive.id) if rescue_drive else None
    if eligibility_reason is None and disc is None:
        eligibility_reason = "No disc in rescue drive."

    # 4. Disc must be fingerprinted (happens on first poll after insertion).
    if eligibility_reason is None and not disc.disc_fingerprint:
        eligibility_reason = "Disc not yet fingerprinted — wait for the next poll."

    # 5. Last completed rip job must have outcome failed or dirty.
    if eligibility_reason is None:
        last_job = _last_completed_rip_job(session, disc.id)
        if last_job is None:
            eligibility_reason = "Disc in rescue drive has not been attempted by the normal pipeline yet."
        elif last_job.outcome not in ("failed", "dirty"):
            eligibility_reason = "Disc in rescue drive is already clean — no rescue needed."
        else:
            eligible = True

    # --- Active rescue run (fetched regardless of eligibility) ---
    # While a run is pending/running the tab stays enabled so the user can
    # always watch progress and cancel.
    current_run = None
    if disc:
        run = session.scalars(
            select(RescueRun)
            .where(
                RescueRun.disc_id == disc.id,
                RescueRun.status.in_(["pending", "running", "interrupted"]),
            )
            .order_by(RescueRun.created_at.desc())
            .limit(1)
        ).first()
        if run is None:
            run = session.scalars(
                select(RescueRun)
                .where(RescueRun.disc_id == disc.id)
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
                "log": run.log or "",
                "cancel_requested": run.cancel_requested,
            }

    run_active = current_run is not None and current_run["status"] in ("pending", "running")
    enabled = eligible or run_active

    disc_data = None
    if disc:
        disc_data = {
            "id": disc.id,
            "temp_name": disc.temp_name,
            "disc_fingerprint": disc.disc_fingerprint,
            "rip_quality": disc.rip_quality,
            "error_message": disc.error_message,
            "status": disc.status.value,
        }

    return jsonify({
        "enabled": enabled,
        "reason": eligibility_reason,
        "disc": disc_data,
        "current_run": current_run,
        "img_exists": img_exists,
        "rescue_dir": rescue_dir,
        "free_gb": free_gb,
        "active_rescue_count": _active_rescue_count(session),
    })


@rescue_bp.route("/log", methods=["GET"])
def rescue_log():
    """Serve run log content from the DB run.log tail.

    The ripper keeps run.log current via _refresh_db_log. The API never
    reads log files directly — the files live on the ripper machine.
    """
    denied = _require_dev()
    if denied:
        return denied

    Session = current_app.config["DB_SESSION"]
    session = Session()

    run_id_str = request.args.get("run_id")
    offset_str = request.args.get("offset", "0")
    try:
        run_id = int(run_id_str)
        offset = int(offset_str)
    except (TypeError, ValueError):
        return jsonify({"error": "run_id and offset must be integers"}), 400

    run = session.get(RescueRun, run_id)
    if run is None:
        return jsonify({"error": f"rescue run {run_id} not found"}), 404

    done = run.status not in ("pending", "running")
    db_bytes = (run.log or "").encode("utf-8")
    safe_offset = max(0, min(offset, len(db_bytes)))
    chunk = db_bytes[safe_offset:]
    return jsonify({
        "text": chunk.decode("utf-8", errors="replace"),
        "offset": safe_offset + len(chunk),
        "done": done,
    })


@rescue_bp.route("/start", methods=["POST"])
def rescue_start():
    denied = _require_dev()
    if denied:
        return denied

    Session = current_app.config["DB_SESSION"]
    session = Session()

    body = request.get_json(silent=True) or {}
    action = body.get("action")
    valid_actions = ("makemkv_direct", "ddrescue", "makemkv_from_image")
    if action not in valid_actions:
        return jsonify({"error": f"action must be one of {valid_actions}"}), 400

    rescue_drive = _get_rescue_drive(session)
    if rescue_drive is None:
        return jsonify({"error": "No rescue drive configured"}), 400

    disc = _disc_in_drive(session, rescue_drive.id)
    if disc is None:
        return jsonify({"error": "No disc in rescue drive"}), 400

    if _active_rescue_count(session) > 0:
        return jsonify({"error": "A rescue run is already in progress"}), 409

    run = RescueRun(
        disc_id=disc.id,
        drive_label=rescue_drive.label,
        action=action,
        status="pending",
        env="dev",
        created_at=naive_utcnow(),
    )
    session.add(run)
    session.commit()
    logger.info("Rescue run %s queued (action=%s, disc=%s)", run.id, action, disc.id)
    return jsonify({"run_id": run.id, "status": "pending"}), 201


@rescue_bp.route("/<int:run_id>/cancel", methods=["POST"])
def rescue_cancel(run_id: int):
    denied = _require_dev()
    if denied:
        return denied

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
    denied = _require_dev()
    if denied:
        return denied

    Session = current_app.config["DB_SESSION"]
    session = Session()

    ripper_dir = session.get(Setting, "ripper_rescue_dir")
    rescue_dir = ripper_dir.value if (ripper_dir and ripper_dir.value) else None
    if not rescue_dir:
        return jsonify({"error": "rescue_dir not configured on ripper"}), 500

    rescue_drive = _get_rescue_drive(session)
    disc = _disc_in_drive(session, rescue_drive.id) if rescue_drive else None
    if disc is None:
        return jsonify({"error": "No disc in rescue drive"}), 400

    if _active_rescue_count(session) > 0:
        return jsonify({"error": "Cannot clear files while a rescue run is active"}), 409

    safe_fp = (disc.disc_fingerprint or "unknown").replace(":", "-")
    work_folder = Path(rescue_dir) / f"{disc.id}-{safe_fp}"
    if not work_folder.exists():
        return jsonify({"cleared": False, "reason": "No rescue folder exists for this disc"})

    import shutil
    try:
        shutil.rmtree(str(work_folder))
        logger.info("Cleared rescue folder: %s", work_folder)
    except Exception as exc:
        return jsonify({"error": f"Failed to clear folder: {exc}"}), 500

    return jsonify({"cleared": True, "path": str(work_folder)})
