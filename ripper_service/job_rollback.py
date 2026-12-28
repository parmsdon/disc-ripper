"""
Shared kill/rollback mechanism for running rip jobs.

Used both when ripping_enabled is toggled off (target_active_count=0)
and when max_rippers is decreased below the current running count
(target_active_count=max_rippers) - both cases reduce to "stop the N
newest running jobs and put them back in the queue."
"""

import logging
import os
import shutil
import subprocess
from pathlib import Path

from sqlalchemy import select

from common.models import CDTrack, Disc, DiscStatus, DiscType, EncodeJob, JobStatus, RipJob, RipQuality
from ripper_service import active_jobs

logger = logging.getLogger(__name__)

_TERMINATE_TIMEOUT_SECONDS = 5
_KILL_TIMEOUT_SECONDS = 5


def _dirty_iso_exists(disc, datastore_root: str) -> bool:
    """Return True if the disc's ISO file is present on disk."""
    disc_label = disc.volume_label or f"disc_{disc.id}"
    iso_path = Path(datastore_root) / disc.raw_path / f"{disc_label}.iso"
    return iso_path.is_file()


def _ripped_or_done(session, disc) -> DiscStatus:
    """Return DiscStatus.done if all encode jobs for the disc are complete,
    DiscStatus.ripped otherwise.
    """
    encode_jobs = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    if encode_jobs and all(ej.status == JobStatus.done for ej in encode_jobs):
        return DiscStatus.done
    return DiscStatus.ripped


def _restore_disc_status(session, disc, datastore_root: str | None = None) -> None:
    """Set disc.status after a cancelled or failed rip, keeping any usable prior result.

    DVD: prior ISO file still on disk → ripped/done.
    CD: at least one good/imperfect track → ripped/done.
    Fallback: infer from the most recent completed rip job.
    """
    if disc.type == DiscType.dvd:
        if (disc.rip_quality in ("clean", "dirty", "rescued")
                and disc.raw_path is not None
                and datastore_root is not None
                and _dirty_iso_exists(disc, datastore_root)):
            disc.status = _ripped_or_done(session, disc)
            return

    if disc.type == DiscType.cd:
        has_usable = any(
            t.rip_quality in (RipQuality.good, RipQuality.imperfect)
            for t in disc.tracks
        )
        if has_usable:
            disc.status = _ripped_or_done(session, disc)
            return

    last_done = session.scalars(
        select(RipJob)
        .where(
            RipJob.disc_id == disc.id,
            RipJob.status.in_([JobStatus.done, JobStatus.error]),
        )
        .order_by(RipJob.created_at.desc())
        .limit(1)
    ).first()
    if last_done is not None:
        disc.status = (
            _ripped_or_done(session, disc)
            if last_done.outcome in ("clean", "dirty")
            else DiscStatus.error
        )
    else:
        disc.status = DiscStatus.cancelled


def rollback_job(session, rip_job: RipJob, cfg: dict) -> None:
    """Roll back one specific rip job (e.g. tray opened mid-rip)."""
    _rollback_one_job(session, rip_job, cfg)


def cancel_all_running_jobs(session, cfg: dict) -> None:
    """Cancel every currently-running rip job immediately.

    Called when the user explicitly presses Stop Ripping.  Unlike
    rollback_excess_jobs (which re-queues if the disc is still present),
    this always sets jobs to cancelled — the user chose to stop.
    """
    running_jobs = session.scalars(
        select(RipJob).where(RipJob.status == JobStatus.running)
    ).all()

    for rip_job in running_jobs:
        _cancel_one_job(session, rip_job, cfg)


def _cancel_one_job(session, rip_job: RipJob, cfg: dict) -> None:
    disc = rip_job.disc
    drive = rip_job.drive
    label = (drive.label or drive.device_path) if drive else "unknown drive"

    active_jobs.mark_rolled_back(rip_job.id)
    _terminate_process(rip_job.id, label)

    if disc is not None:
        scratch_dir = str(Path(cfg["storage"]["scratch_dir"]) / str(disc.id))
        _cleanup_scratch_dir(scratch_dir)

    rip_job.started_at = None
    rip_job.scheduled_start = None
    rip_job.progress_percent = None
    rip_job.progress_stage = None
    rip_job.status = JobStatus.cancelled
    rip_job.outcome = "cancelled"
    rip_job.error_message = "Stopped by user"

    if disc is not None and disc.status in (DiscStatus.queued, DiscStatus.ripping, DiscStatus.building):
        datastore_root = cfg.get("storage", {}).get("datastore_root")
        _restore_disc_status(session, disc, datastore_root)
        disc.error_message = None

    session.commit()
    logger.info(
        "Cancelled rip job %s (disc %s) on %s — Stop Ripping",
        rip_job.id, disc.id if disc else None, label,
    )


def rollback_excess_jobs(session, target_active_count: int, cfg: dict) -> None:
    """
    Kill and reset running RipJobs down to target_active_count, newest
    (most recently started) first - the newest jobs have the least
    progress to lose.
    """
    running_jobs = session.scalars(
        select(RipJob)
        .where(RipJob.status == JobStatus.running)
        .order_by(RipJob.started_at.desc())
    ).all()

    excess_count = len(running_jobs) - target_active_count
    if excess_count <= 0:
        return

    for rip_job in running_jobs[:excess_count]:
        _rollback_one_job(session, rip_job, cfg)


def _rollback_one_job(session, rip_job: RipJob, cfg: dict) -> None:
    disc = rip_job.disc
    drive = rip_job.drive
    label = (drive.label or drive.device_path) if drive else "unknown drive"

    active_jobs.mark_rolled_back(rip_job.id)
    _terminate_process(rip_job.id, label)

    if disc is not None:
        scratch_dir = str(Path(cfg["storage"]["scratch_dir"]) / str(disc.id))
        _cleanup_scratch_dir(scratch_dir)

    rip_job.started_at = None
    rip_job.scheduled_start = None
    rip_job.progress_percent = None
    rip_job.progress_stage = None

    # Rule 3: only re-queue if the disc is still in the drive.
    # If disc.drive_id is None the disc was physically removed while ripping —
    # re-queuing would cause the job to start against whatever disc comes next.
    disc_in_drive = disc is not None and disc.drive_id is not None
    if disc_in_drive:
        rip_job.status = JobStatus.queued
        disc.status = DiscStatus.queued
    else:
        rip_job.status = JobStatus.cancelled
        rip_job.outcome = "cancelled"
        rip_job.error_message = "Disc ejected while ripping; re-insert to retry"
        if disc is not None and disc.status in (DiscStatus.queued, DiscStatus.ripping, DiscStatus.building):
            datastore_root = cfg.get("storage", {}).get("datastore_root")
            _restore_disc_status(session, disc, datastore_root)

    session.commit()

    if disc_in_drive:
        logger.info(
            "Rolled back rip job %s (disc %s) on %s — reset to queued",
            rip_job.id, disc.id if disc else None, label,
        )
    else:
        logger.info(
            "Rolled back rip job %s (disc %s) on %s — disc no longer in drive, set to error",
            rip_job.id, disc.id if disc else None, label,
        )


def _terminate_process(rip_job_id: int, label: str) -> None:
    process = active_jobs.get_process(rip_job_id)
    if process is None or process.poll() is not None:
        return  # not tracked yet, or already exited on its own

    process.terminate()
    try:
        process.wait(timeout=_TERMINATE_TIMEOUT_SECONDS)
        return
    except subprocess.TimeoutExpired:
        logger.warning("Rip job %s on %s did not stop after terminate() - killing", rip_job_id, label)

    process.kill()
    try:
        process.wait(timeout=_KILL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("Rip job %s on %s did not die even after kill()", rip_job_id, label)


def _cleanup_scratch_dir(scratch_dir: str) -> None:
    try:
        shutil.rmtree(scratch_dir)
    except FileNotFoundError:
        pass  # already removed by another path, nothing to do
    except OSError as e:
        logger.warning("Failed to clean up scratch dir %s: %s", scratch_dir, e)
