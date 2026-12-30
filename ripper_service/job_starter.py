"""
Slot-aware rip job starting: gates queued RipJobs behind the global
ripping_enabled control, promotes them to running up to the configured
max_rippers concurrency limit, and spawns the actual dvdbackup/mkisofs
(DVD) or cdparanoia (CD) work in a background thread so the main poll
loop keeps running for other drives/region-reads/ejects.

RipJob.status stays "running" across both the dvdbackup and mkisofs
sub-steps (DVD) or across all tracks processed in one run (CD) - it's
Disc.status that distinguishes "ripping" (copying disc content) from
"building" (constructing the ISO, DVD only) for the UI.
"""

import logging
import os
import re
import shutil
import threading
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select

from common.config import get_store_path
from common.disc_paths import rename_iso_at_lock
from common.encode_invalidation import invalidate_encode_jobs_for_rerip
from common.encode_queue import create_encode_jobs
from common.models import CDTrack, Disc, DiscStatus, DiscType, Drive, EncodeJob, JobStatus, RescueRun, RipJob, RipQuality, Setting, naive_utcnow
from ripper_service import active_jobs
from ripper_service.cd_toc import read_table_of_contents
from ripper_service.job_rollback import cancel_all_running_jobs, rollback_excess_jobs, rollback_job
from ripper_service.log_writer import write_log_event
from ripper_service.region_patcher import patch_region_if_needed
from ripper_service.disc_id import compute_dvd_id
from ripper_service.makemkv_worker import run_makemkv
from ripper_service.rip_worker import (
    check_iso_completeness,
    read_disc_size_bytes,
    run_cdparanoia,
    run_dvdbackup,
    run_mkisofs,
    scan_for_copy_protection,
)

logger = logging.getLogger(__name__)

# MakeMKV log parsing for error extraction
_MKV_MSG_TEXT_RE = re.compile(r'^MSG:\d+,\d+,\d+,"([^"]*)"')
_MKV_ERR_KW_RE   = re.compile(r'(fail|error|cannot|unable)', re.IGNORECASE)
_MKV_HARMLESS_RE = re.compile(r'(AUTHENTICATION|work.{0,5}around|scrambled)', re.IGNORECASE)
_MKV_BACKUP_FAILED_RE = re.compile(r'Backup failed', re.IGNORECASE)

_MAX_RIPPERS_KEY = "max_rippers"
_DEFAULT_MAX_RIPPERS = 1
_FAKE_RIP_MODE_KEY = "fake_rip_mode"
_FAKE_DIRTY_MODE_KEY = "fake_dirty_mode"
_RIPPING_ENABLED_KEY = "ripping_enabled"
_DEFAULT_RIPPING_ENABLED = False
_RIPPING_DRAINING_KEY = "ripping_draining"
_STOP_RIPPING_COMMAND_KEY = "stop_ripping_command"

# Tracks whether we have already logged "Ripping paused: waiting for N rips"
# for the current drain session, to avoid flooding the log on every 3-second poll.
_drain_logged = False

# fake_dirty_mode only ever injects a simulated read error on this one
# drive, so testing dirty-rip detection doesn't make every fake rip dirty.
_FAKE_DIRTY_DRIVE_LABEL = "Drive 1"


def _check_dvd_fingerprint_match(rip_job_id: int, device_path: str, disc_id: int, session_factory) -> bool:
    """Rule 4: verify the disc in the drive matches the job's disc before ripping.

    Returns True if fingerprints match or cannot be compared.  Returns False
    (and marks the job as error) on a definite mismatch — meaning the disc was
    swapped after the job was queued.
    """
    session = session_factory()
    try:
        disc = session.get(Disc, disc_id)
        expected = disc.disc_fingerprint if disc is not None else None
    finally:
        session.close()

    if not expected:
        return True  # nothing stored to compare against; don't block

    actual = compute_dvd_id(device_path)
    if not actual:
        return True  # fingerprint computation failed; don't block

    if actual == expected:
        return True

    logger.error(
        "Job %s aborted: disc in %s has fingerprint %r but disc #%s expects %r — "
        "disc was swapped after job was queued",
        rip_job_id, device_path, actual, disc_id, expected,
    )
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = session.get(Disc, disc_id)
        if rip_job is not None:
            rip_job.status = JobStatus.cancelled
            rip_job.outcome = "cancelled"
            rip_job.error_message = "Wrong disc in drive at job start (disc was swapped)"
        if disc is not None and disc.status == DiscStatus.ripping:
            has_usable_iso = disc.rip_quality in ("clean", "dirty", "rescued") and disc.raw_path
            disc.status = DiscStatus.ripped if has_usable_iso else DiscStatus.cancelled
        session.commit()
    finally:
        session.close()
    return False


def _check_cd_fingerprint_match(rip_job_id: int, device_path: str, disc_id: int,
                                 expected_fp: str | None, session_factory) -> bool:
    """Rule 4 for CDs: same contract as _check_dvd_fingerprint_match."""
    if not expected_fp:
        return True

    toc = read_table_of_contents(device_path)
    actual = toc.get("fingerprint")
    if not actual:
        return True

    if actual == expected_fp:
        return True

    logger.error(
        "Job %s aborted: CD in %s has fingerprint %r but disc #%s expects %r — "
        "disc was swapped after job was queued",
        rip_job_id, device_path, actual, disc_id, expected_fp,
    )
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = session.get(Disc, disc_id)
        if rip_job is not None:
            rip_job.status = JobStatus.cancelled
            rip_job.outcome = "cancelled"
            rip_job.error_message = "Wrong disc in drive at job start (disc was swapped)"
        if disc is not None and disc.status == DiscStatus.ripping:
            has_usable_iso = disc.rip_quality in ("clean", "dirty", "rescued") and disc.raw_path
            disc.status = DiscStatus.ripped if has_usable_iso else DiscStatus.cancelled
        session.commit()
    finally:
        session.close()
    return False


def _repair_stuck_ripping_discs(session, cfg) -> None:
    """Safety net: find discs stuck at status=ripping for >5 minutes and restore them.

    Covers two cases:
    - Case A: no running job, last completed job is >5 min old (original case).
    - Case B: a job is still marked 'running' in the DB but its thread has died
      (crash without cleanup), and the job was started/created >5 min ago.

    The 5-minute grace period prevents racing a job that is just launching.
    For Case B the orphaned job is marked error before restoring disc status.
    """
    datastore_root = cfg.get("storage", {}).get("datastore_root")
    five_min_ago = naive_utcnow() - timedelta(minutes=5)

    # Case A: no running job at all, but a completed job older than 5 min exists.
    case_a = session.scalars(
        select(Disc)
        .where(
            Disc.status == DiscStatus.ripping,
            ~select(RipJob.id).where(
                RipJob.disc_id == Disc.id,
                RipJob.status == JobStatus.running,
            ).correlate(Disc).exists(),
            select(RipJob.id).where(
                RipJob.disc_id == Disc.id,
                RipJob.status.in_([JobStatus.done, JobStatus.error]),
                RipJob.completed_at < five_min_ago,
            ).correlate(Disc).exists(),
        )
    ).all()

    # Case B: has a 'running' job started/created >5 min ago but no live thread.
    case_b = session.scalars(
        select(Disc)
        .where(
            Disc.status == DiscStatus.ripping,
            select(RipJob.id).where(
                RipJob.disc_id == Disc.id,
                RipJob.status == JobStatus.running,
            ).correlate(Disc).exists(),
            # No completed jobs at all (crashed before recording any outcome)
            ~select(RipJob.id).where(
                RipJob.disc_id == Disc.id,
                RipJob.status.in_([JobStatus.done, JobStatus.error]),
            ).correlate(Disc).exists(),
        )
    ).all()

    repaired = []

    for disc in case_a:
        disc_job_ids = session.scalars(
            select(RipJob.id).where(RipJob.disc_id == disc.id)
        ).all()
        if any(active_jobs.is_alive(jid) for jid in disc_job_ids):
            continue
        old_status = disc.status
        _restore_disc_status(session, disc, datastore_root)
        logger.warning(
            "Safety net (A): disc #%s (%s) stuck at %s — no running job for >5 min — "
            "restored to %s",
            disc.id, disc.disc_fingerprint, old_status.value, disc.status.value,
        )
        repaired.append(disc.id)

    for disc in case_b:
        orphaned = session.scalars(
            select(RipJob).where(
                RipJob.disc_id == disc.id,
                RipJob.status == JobStatus.running,
            )
        ).all()
        # Only act if no live thread AND the job is old enough
        old_enough = any(
            (j.started_at or j.created_at) is not None
            and (j.started_at or j.created_at) < five_min_ago
            for j in orphaned
        )
        if not old_enough:
            continue
        if any(active_jobs.is_alive(j.id) for j in orphaned):
            continue
        for j in orphaned:
            j.status = JobStatus.error
            j.outcome = "failed"
            j.completed_at = naive_utcnow()
            j.error_message = "Job thread crashed without recording an outcome"
        old_status = disc.status
        _restore_disc_status(session, disc, datastore_root)
        logger.warning(
            "Safety net (B): disc #%s (%s) stuck at %s — job(s) %s crashed without "
            "completing — marked error and restored to %s",
            disc.id, disc.disc_fingerprint, old_status.value,
            [j.id for j in orphaned], disc.status.value,
        )
        repaired.append(disc.id)

    if repaired:
        session.commit()


def start_eligible_rip_jobs(session, cfg: dict, session_factory) -> None:
    global _drain_logged
    now = naive_utcnow()
    datastore_root = cfg.get("storage", {}).get("datastore_root")

    _repair_stuck_ripping_discs(session, cfg)

    ripping_enabled = _get_ripping_enabled(session)
    max_rippers = _get_max_rippers(session)
    fake_rip_mode = _get_fake_rip_mode(session)
    fake_dirty_mode = _get_fake_dirty_mode(session)

    if os.environ.get("DISCRIPPER_ENV") == "prod":
        if fake_rip_mode:
            logger.warning("fake_rip_mode=true is set but ignored in prod environment")
            fake_rip_mode = False
        if fake_dirty_mode:
            logger.warning("fake_dirty_mode=true is set but ignored in prod environment")
            fake_dirty_mode = False

    if not ripping_enabled:
        _drain_logged = False  # reset so the next drain session logs fresh

        if _get_stop_ripping_command(session):
            # Explicit user Stop Ripping: cancel every running job immediately,
            # including ones with a live thread.
            cancel_all_running_jobs(session, cfg)
            _clear_stop_ripping_command(session)
        else:
            # Passive case (ripper startup wrote ripping_enabled=false, or
            # similar background event): only roll back jobs that have no live
            # thread — a live thread is genuinely ripping and must not be
            # interrupted by an incidental ripping_enabled=false.
            stale = [
                j for j in session.scalars(
                    select(RipJob).where(RipJob.status == JobStatus.running)
                ).all()
                if not active_jobs.is_alive(j.id)
            ]
            for rip_job in stale:
                rollback_job(session, rip_job, cfg)

        return  # never start new jobs while stopped

    # Drain mode: a "Pause Ripping" request was made.  Let running jobs finish,
    # then automatically disable ripping.  No new jobs start while draining.
    ripping_draining = _get_ripping_draining(session)
    if ripping_draining:
        running_count = _count_running(session)
        if not _drain_logged:
            logger.info("Ripping paused: waiting for %d running rip(s)", running_count)
            _drain_logged = True
        if running_count == 0:
            _finish_drain(session)
            _drain_logged = False
        return  # never start new jobs while draining

    _drain_logged = False  # reset when not draining (drain was cleared externally)

    active_count = _count_running(session)
    if active_count > max_rippers:
        rollback_excess_jobs(session, max_rippers, cfg)
        active_count = _count_running(session)

    queued_jobs = session.scalars(
        select(RipJob)
        .where(RipJob.status == JobStatus.queued)
        .order_by(RipJob.created_at)
    ).all()

    # Determine if any rescue run is active so we can skip the rescue drive.
    _rescue_drive_id: int | None = None
    _has_active_rescue = False
    if cfg.get("drives"):
        rescue_device = cfg["drives"][0].get("device")
        if rescue_device:
            rescue_drive_row = session.scalar(
                select(Drive).where(Drive.device_path == rescue_device)
            )
            if rescue_drive_row:
                _rescue_drive_id = rescue_drive_row.id
                _has_active_rescue = session.scalar(
                    select(func.count(RescueRun.id)).where(
                        RescueRun.status.in_(["pending", "running"])
                    )
                ) > 0

    for rip_job in queued_jobs:
        if active_count >= max_rippers:
            break

        disc = rip_job.disc
        drive = rip_job.drive

        if disc is None or drive is None:
            logger.warning("RipJob %s missing disc/drive - skipping", rip_job.id)
            continue

        if drive.tray_open is True:
            logger.info(
                "RipJob %s: drive %s tray is open - skipping until disc reseated",
                rip_job.id, drive.label or drive.device_path,
            )
            continue

        if _has_active_rescue and rip_job.drive_id == _rescue_drive_id:
            logger.debug(
                "RipJob %s: skipping rescue drive (rescue run active)", rip_job.id
            )
            continue

        label = drive.label or drive.device_path

        # Rule 1: disc must still be associated with this job's drive.
        # If disc.drive_id is None the disc was ejected; if it points elsewhere
        # the drive now holds a different disc. Either way, cancel this job so it
        # cannot start against the wrong physical disc.
        if disc.drive_id != rip_job.drive_id:
            logger.warning(
                "Job %s: disc #%s not in drive %s (disc.drive_id=%r) — "
                "disc ejected or swapped; cancelling stale job",
                rip_job.id, disc.id, label, disc.drive_id,
            )
            rip_job.status = JobStatus.cancelled
            rip_job.outcome = "cancelled"
            rip_job.error_message = "Disc ejected or swapped before rip could start"
            _restore_disc_status(session, disc, datastore_root)
            session.commit()
            continue
        inject_dirty = fake_dirty_mode and drive.label == _FAKE_DIRTY_DRIVE_LABEL

        rip_job.status = JobStatus.running
        rip_job.started_at = now
        disc.status = DiscStatus.ripping
        session.commit()

        write_log_event(session_factory, "rip_started", drive_label=label, disc_id=disc.id, working_title=disc.temp_name)

        active_count += 1

        if disc.type == DiscType.dvd:
            scratch_dir = str(Path(cfg["storage"]["scratch_dir"]) / str(disc.id))
            disc_label = disc.volume_label or f"disc_{disc.id}"
            thread = threading.Thread(
                target=_run_job,
                args=(
                    rip_job.id, drive.device_path, scratch_dir, disc_label, fake_rip_mode,
                    session_factory, label, cfg, inject_dirty,
                ),
                daemon=True,
            )
        else:
            thread = threading.Thread(
                target=_run_cd_job,
                args=(rip_job.id, drive.device_path, fake_rip_mode, label, cfg, inject_dirty, session_factory),
                daemon=True,
            )

        active_jobs.register(rip_job.id, thread)
        thread.start()

        logger.info(
            "Started rip job %s for disc %s (%s) on %s (fake_rip_mode=%s, inject_dirty=%s)",
            rip_job.id, disc.id, disc.type.value, label, fake_rip_mode, inject_dirty,
        )


def _count_running(session) -> int:
    return len(session.scalars(select(RipJob).where(RipJob.status == JobStatus.running)).all())


def _get_max_rippers(session) -> int:
    setting = session.get(Setting, _MAX_RIPPERS_KEY)
    return int(setting.value) if setting else _DEFAULT_MAX_RIPPERS


def _get_fake_rip_mode(session) -> bool:
    setting = session.get(Setting, _FAKE_RIP_MODE_KEY)
    return setting.value == "true" if setting else False


def _get_fake_dirty_mode(session) -> bool:
    setting = session.get(Setting, _FAKE_DIRTY_MODE_KEY)
    return setting.value == "true" if setting else False


def _get_ripping_enabled(session) -> bool:
    setting = session.get(Setting, _RIPPING_ENABLED_KEY)
    return setting.value == "true" if setting else _DEFAULT_RIPPING_ENABLED


def _get_ripping_draining(session) -> bool:
    setting = session.get(Setting, _RIPPING_DRAINING_KEY)
    return setting.value == "true" if setting else False


def _get_stop_ripping_command(session) -> bool:
    setting = session.get(Setting, _STOP_RIPPING_COMMAND_KEY)
    return setting.value == "true" if setting else False


def _clear_stop_ripping_command(session) -> None:
    setting = session.get(Setting, _STOP_RIPPING_COMMAND_KEY)
    if setting:
        setting.value = "false"
        session.commit()


def _finish_drain(session) -> None:
    """Auto-disable ripping after the last running job finishes during drain mode."""
    for key in (_RIPPING_DRAINING_KEY, _RIPPING_ENABLED_KEY):
        setting = session.get(Setting, key)
        if setting:
            setting.value = "false"
        else:
            session.add(Setting(key=key, value="false"))
    session.commit()
    logger.info("Ripping stopped after pause")


def _mark_disc_protected(
    rip_job_id: int, reason: str, label: str, session_factory,
    dvdbackup_outcome: str = "not_run",
    makemkv_start: datetime | None = None,
) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            logger.warning("RipJob %s vanished before protected handling", rip_job_id)
            return
        disc = rip_job.disc
        rip_job.status = JobStatus.error
        rip_job.completed_at = naive_utcnow()
        rip_job.outcome = "failed"
        rip_job.dvdbackup_outcome = dvdbackup_outcome
        rip_job.makemkv_outcome = "not_run"
        if rip_job.started_at:
            end = makemkv_start or rip_job.completed_at
            rip_job.dvdbackup_seconds = (end - rip_job.started_at).total_seconds() if dvdbackup_outcome != "not_run" else None
        if disc is not None:
            disc.status = DiscStatus.protected
            disc.error_message = reason
        session.commit()
        logger.warning("DVD disc #%s appears copy protected: %s", disc.id if disc else "?", reason)
    finally:
        session.close()


def _get_disc_id(rip_job_id: int, session_factory) -> int | None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        return rip_job.disc_id if rip_job else None
    finally:
        session.close()


def _set_job_launch_error(rip_job_id: int, error_message: str, session_factory) -> None:
    """Mark a job error when it failed before any subprocess was launched."""
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            return
        if rip_job.status != JobStatus.running:
            return  # already handled by another path (e.g. rolled back)
        rip_job.status = JobStatus.error
        rip_job.outcome = "failed"
        rip_job.completed_at = naive_utcnow()
        rip_job.error_message = error_message
        disc = rip_job.disc
        if disc is not None and disc.status == DiscStatus.ripping:
            disc.status = DiscStatus.error
            disc.error_message = error_message
        session.commit()
        logger.error("Rip job %s failed to launch: %s", rip_job_id, error_message)
    except Exception:
        logger.exception("Failed to record launch error for rip job %s", rip_job_id)
    finally:
        session.close()


def _set_rip_reason(rip_job_id: int, reason: str, session_factory) -> None:
    """Set disc.rip_reason and update progress_stage to signal MakeMKV re-rip in UI.

    rip_method is intentionally NOT set here: it must only change when a MakeMKV
    rip succeeds (see _finish_success_makemkv).  Writing it here would clobber the
    prior rip's method on a failed re-rip, misrepresenting the ISO that was kept.
    """
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            return
        disc = rip_job.disc
        if disc is not None:
            disc.rip_reason = reason
        rip_job.progress_stage = "MakeMKV"
        rip_job.progress_updated_at = naive_utcnow()
        session.commit()
    finally:
        session.close()


def _append_to_log(rip_job_id: int, text: str, session_factory) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is not None:
            rip_job.log = (rip_job.log + "\n\n" if rip_job.log else "") + text
            session.commit()
    finally:
        session.close()


def _finish_success_makemkv(
    rip_job_id: int, label: str, disc_id: int, iso_dir, cfg: dict,
    scratch_dir: str, session_factory, dirty: bool = False,
    dvdbackup_outcome: str = "not_run",
    makemkv_start: datetime | None = None,
) -> None:
    """Like _finish_success but sets rip_method="makemkv" and keeps rip_reason."""
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = session.get(Disc, disc_id)
        if rip_job is None or disc is None:
            logger.warning("RipJob %s or disc %s vanished before MakeMKV completion", rip_job_id, disc_id)
            return

        relative_path = str(iso_dir.relative_to(Path(cfg["storage"]["datastore_root"])))
        disc.raw_path = relative_path
        disc.ripped_at = naive_utcnow()
        if disc.drive is not None and disc.drive.physical_drive is not None:
            disc.ripped_in_region = disc.drive.physical_drive.region

        disc_label = disc.volume_label or f"disc_{disc.id}"
        iso_path = str(iso_dir / f"{disc_label}.iso")
        original_region = patch_region_if_needed(iso_path, disc.id)
        if original_region is not None:
            disc.ripped_in_region = f"0x{original_region:02X}"

        disc.rip_method = "makemkv"
        # Keep disc.rip_reason (do not clear it — UI shows "MakeMKV · protected" etc.)
        # MakeMKV path: no byte count available, so pass None — a dirty MakeMKV rip
        # never replaces a rescued result (no way to compare quality).
        replace = _should_replace(session, disc, dirty, new_unreadable_bytes=None)
        if replace:
            disc.rip_quality = "dirty" if dirty else "clean"
            disc.needs_rerip = dirty
            disc.error_message = None  # clear any error from a previous failed attempt
            disc.installed_rip_job_id = rip_job.id
        else:
            logger.info(
                "RipJob %s (MakeMKV): keeping existing result for disc #%s (new rip is not better)",
                rip_job_id, disc_id,
            )
        disc.status = DiscStatus.ripped

        rip_job.status = JobStatus.done
        rip_job.completed_at = naive_utcnow()
        rip_job.outcome = "dirty" if dirty else "clean"
        rip_job.dvdbackup_outcome = dvdbackup_outcome
        rip_job.makemkv_outcome = "clean"
        if makemkv_start and rip_job.started_at:
            rip_job.dvdbackup_seconds = (makemkv_start - rip_job.started_at).total_seconds()
        if makemkv_start and rip_job.completed_at:
            rip_job.makemkv_seconds = (rip_job.completed_at - makemkv_start).total_seconds()
        try:
            rip_job.iso_size_bytes = os.path.getsize(iso_path)
        except OSError:
            pass
        session.commit()
        logger.info(
            "MakeMKV rip job %s (%s) completed — ISO at %s (rip_quality=%s, reason=%s)",
            rip_job_id, label, relative_path, disc.rip_quality, disc.rip_reason,
        )

        datastore_root = cfg["storage"]["datastore_root"]
        n_inv, n_running = invalidate_encode_jobs_for_rerip(session, disc_id, datastore_root)
        if n_inv:
            logger.info("Invalidated %d encode job(s) for disc #%s (%d running)", n_inv, disc_id, n_running)
            write_log_event(session_factory, "encodes_invalidated", drive_label=label,
                disc_id=disc_id, working_title=disc.temp_name,
                outcome=f"{n_inv} jobs invalidated")

        if disc.name_confirmed and disc.type == DiscType.dvd:
            rename_iso_at_lock(disc_id, disc.temp_name, disc.raw_path, datastore_root)

        try:
            n = create_encode_jobs(session, disc_id, "dvd")
            if n:
                logger.info("Queued %d encode job(s) for disc #%s", n, disc_id)
        except Exception:
            logger.exception("Failed to create encode jobs for disc #%s — rip completion stands", disc_id)

        elapsed = (rip_job.completed_at - rip_job.started_at).total_seconds() if rip_job.started_at else None
        write_log_event(session_factory, "makemkv_completed", drive_label=label, disc_id=disc_id,
            working_title=disc.temp_name, outcome=disc.rip_quality)
        write_log_event(session_factory, "rip_completed", drive_label=label, disc_id=disc_id,
            working_title=disc.temp_name, outcome=disc.rip_quality, elapsed_seconds=elapsed)
    finally:
        session.close()
        _cleanup_scratch_dir(scratch_dir)


def _fail_job_both(
    rip_job_id: int, label: str, first_failure_summary: str,
    mkv_result: dict, scratch_dir: str, session_factory,
    disc_id: int = None,
    datastore_root: str | None = None,
    dvdbackup_outcome: str = "failed",
    makemkv_start: datetime | None = None,
) -> None:
    """Fail a job after both dvdbackup and MakeMKV fallback failed."""
    mkv_error = _extract_mkv_error_message(mkv_result.get("log") or "MakeMKV failed", mkv_result.get("return_code"))
    combined = f"dvdbackup: {first_failure_summary}; MakeMKV fallback: {mkv_error}"
    write_log_event(session_factory, "makemkv_failed", drive_label=label,
        disc_id=disc_id, outcome="error", detail=mkv_error[:300] if mkv_error else None)
    _fail_job(
        rip_job_id, label,
        {"log": mkv_result.get("log", ""), "return_code": mkv_result.get("return_code")},
        scratch_dir, session_factory,
        error_override=combined,
        datastore_root=datastore_root,
        dvdbackup_outcome=dvdbackup_outcome,
        makemkv_outcome="failed",
        makemkv_start=makemkv_start,
    )


def _compute_main_title_loss_dvdbackup(dvdbackup_log: str, scratch_dir: str, disc_label: str) -> "int | None":
    """Compute bytes of main feature lost in a dirty dvdbackup rip.

    Parses dvdbackup error lines ('Error reading … VTS_XX_Y.VOB' on one line,
    'padding N blocks' on the next) and sums those that fall in the main
    feature (the VTS with the largest total VOB size in scratch_dir).

    Returns:
        None  — could not determine (no scratch dir, missing files, parse error)
        0     — main title intact
        N > 0 — N bytes of main feature affected
    """
    video_ts_dir = Path(scratch_dir) / disc_label / "VIDEO_TS"
    if not video_ts_dir.is_dir():
        video_ts_dir = Path(scratch_dir) / "VIDEO_TS"
    if not video_ts_dir.is_dir():
        return None

    # Build VTS → total VOB size map from scratch dir.
    vts_sizes: dict[int, int] = {}
    for f in video_ts_dir.glob("VTS_*_*.VOB"):
        m = re.match(r"VTS_(\d+)_\d+\.VOB$", f.name, re.IGNORECASE)
        if not m:
            continue
        vts_num = int(m.group(1))
        try:
            vts_sizes[vts_num] = vts_sizes.get(vts_num, 0) + f.stat().st_size
        except OSError:
            pass

    if not vts_sizes:
        return None

    main_vts = max(vts_sizes, key=vts_sizes.get)

    # Parse dvdbackup log: 'Error reading … VTS_XX_Y.VOB' and 'padding N blocks'
    # appear on separate consecutive lines (not 'count N' on the same line).
    # Track the last-seen VTS and attribute padding blocks to it.
    _vts_re = re.compile(r"Error reading.*?VTS_(\d+)_\d+\.VOB", re.IGNORECASE)
    _pad_re = re.compile(r"padding\s+(\d+)\s+blocks", re.IGNORECASE)
    current_vts: "int | None" = None
    total_lost = 0
    for line in dvdbackup_log.splitlines():
        vts_m = _vts_re.search(line)
        if vts_m:
            current_vts = int(vts_m.group(1))
        pad_m = _pad_re.search(line)
        if pad_m and current_vts is not None:
            if current_vts == main_vts:
                total_lost += int(pad_m.group(1)) * 2048

    return total_lost


def _run_job(rip_job_id, device_path, scratch_dir, disc_label, fake_rip_mode, session_factory, label, cfg, inject_dirty) -> None:
    try:
        _run_job_inner(rip_job_id, device_path, scratch_dir, disc_label, fake_rip_mode, session_factory, label, cfg, inject_dirty)
    except Exception:
        logger.exception("Unexpected error in DVD rip job %s — marking as error", rip_job_id)
        _set_job_launch_error(rip_job_id, "Unexpected error — see service logs", session_factory)
        active_jobs.unregister(rip_job_id)


def _run_job_inner(rip_job_id, device_path, scratch_dir, disc_label, fake_rip_mode, session_factory, label, cfg, inject_dirty) -> None:
    # Get disc_id upfront so we can compute iso_path before any sub-step.
    disc_id = _get_disc_id(rip_job_id, session_factory)
    if disc_id is None:
        _set_job_launch_error(rip_job_id, "No disc associated with job at launch", session_factory)
        active_jobs.unregister(rip_job_id)
        return

    # Rule 4: abort if the disc in the drive doesn't match this job's disc.
    if not _check_dvd_fingerprint_match(rip_job_id, device_path, disc_id, session_factory):
        active_jobs.unregister(rip_job_id)
        return

    dvd_cfg = cfg.get("dvd", {})
    rip_method = dvd_cfg.get("rip_method", "dvdbackup")
    # Never attempt real MakeMKV in fake mode — fake dvdbackup handles the test path.
    makemkv_fallback = dvd_cfg.get("makemkv_fallback", False) and not fake_rip_mode

    iso_dir = get_store_path(cfg, "dvd_store", "raw", str(disc_id))
    iso_path = str(iso_dir / f"{disc_label}.iso")

    # ── MakeMKV primary mode ──────────────────────────────────────────────────
    if rip_method == "makemkv":
        _update_rip_job_progress(rip_job_id, 0, "Starting MakeMKV rip", session_factory)
        makemkv_start = naive_utcnow()
        result = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
        if active_jobs.was_rolled_back(rip_job_id):
            logger.info("Rip job %s rolled back during MakeMKV rip", rip_job_id)
            active_jobs.unregister(rip_job_id)
            return
        if result["success"]:
            _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                dirty=result.get("dirty", False), dvdbackup_outcome="not_run", makemkv_start=makemkv_start)
        else:
            mkv_err = _extract_mkv_error_message(result.get("log") or "", result.get("return_code"))
            _fail_job(rip_job_id, label, result, scratch_dir, session_factory, error_override=mkv_err,
                datastore_root=cfg["storage"]["datastore_root"],
                dvdbackup_outcome="not_run", makemkv_outcome="failed", makemkv_start=makemkv_start)
        active_jobs.unregister(rip_job_id)
        return

    # ── dvdbackup path ────────────────────────────────────────────────────────
    scan = scan_for_copy_protection(device_path, fake_rip_mode)
    if scan["protected"]:
        write_log_event(session_factory, "dvdbackup_protected", drive_label=label,
            disc_id=disc_id, outcome="protected", detail=scan["reason"])
        if makemkv_fallback:
            _append_to_log(
                rip_job_id,
                f"[dvdbackup] Protection detected: {scan['reason']}\n[MakeMKV] Falling back to MakeMKV",
                session_factory,
            )
            _set_rip_reason(rip_job_id, "protected", session_factory)
            write_log_event(session_factory, "makemkv_fallback", drive_label=label,
                disc_id=disc_id, detail="copy protection detected")
            makemkv_start = naive_utcnow()
            result = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
            if active_jobs.was_rolled_back(rip_job_id):
                logger.info("Rip job %s rolled back during MakeMKV protected fallback", rip_job_id)
                active_jobs.unregister(rip_job_id)
                return
            if result["success"]:
                _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                    dirty=result.get("dirty", False), dvdbackup_outcome="not_run", makemkv_start=makemkv_start)
            else:
                mkv_err = _extract_mkv_error_message(result.get("log") or "MakeMKV failed", result.get("return_code"))
                write_log_event(session_factory, "makemkv_failed", drive_label=label,
                    disc_id=disc_id, outcome="error", detail=mkv_err[:300])
                _append_to_log(rip_job_id, f"[MakeMKV] Failed ({mkv_err})", session_factory)
                _fail_job(rip_job_id, label, {}, scratch_dir, session_factory,
                    error_override=f"Protected disc: MakeMKV failed — {mkv_err}",
                    datastore_root=cfg["storage"]["datastore_root"],
                    dvdbackup_outcome="not_run", makemkv_outcome="failed", makemkv_start=makemkv_start)
        else:
            _mark_disc_protected(rip_job_id, scan["reason"], label, session_factory,
                dvdbackup_outcome="not_run")
        active_jobs.unregister(rip_job_id)
        return

    disc_size_bytes: "int | None" = None
    if not fake_rip_mode:
        disc_size_bytes = read_disc_size_bytes(device_path)
        if disc_size_bytes:
            logger.debug("Rip job %s: disc size %d bytes", rip_job_id, disc_size_bytes)

    try:
        result = run_dvdbackup(
            device_path, scratch_dir, disc_label, fake_rip_mode, rip_job_id, session_factory,
            inject_dirty=inject_dirty,
        )
    except Exception:
        logger.exception("Unexpected error running rip job %s", rip_job_id)
        result = {"success": False, "log": "Unexpected error — see service logs", "return_code": None}

    if active_jobs.was_rolled_back(rip_job_id):
        logger.info("Rip job %s was rolled back externally — skipping normal completion handling", rip_job_id)
        active_jobs.unregister(rip_job_id)
        return

    if result.get("timed_out"):
        write_log_event(session_factory, "dvdbackup_failed", drive_label=label,
            disc_id=disc_id, outcome="error", detail="Timed out after 60 minutes")
        if makemkv_fallback:
            _append_to_log(
                rip_job_id,
                "[dvdbackup] Timed out after 60 minutes\n[MakeMKV] Falling back to MakeMKV",
                session_factory,
            )
            _set_rip_reason(rip_job_id, "dvdbackup_failed", session_factory)
            _cleanup_scratch_dir(scratch_dir)
            write_log_event(session_factory, "makemkv_fallback", drive_label=label,
                disc_id=disc_id, detail="dvdbackup timed out after 60 minutes")
            makemkv_start = naive_utcnow()
            result_mkv = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
            if active_jobs.was_rolled_back(rip_job_id):
                active_jobs.unregister(rip_job_id)
                return
            if result_mkv["success"]:
                _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                    dirty=result_mkv.get("dirty", False), dvdbackup_outcome="timed_out", makemkv_start=makemkv_start)
            else:
                _fail_job_both(rip_job_id, label, "dvdbackup timed out after 60 minutes", result_mkv,
                    scratch_dir, session_factory, disc_id=disc_id, datastore_root=cfg["storage"]["datastore_root"],
                    dvdbackup_outcome="timed_out", makemkv_start=makemkv_start)
        else:
            _mark_disc_protected(
                rip_job_id,
                "Rip timed out after 60 minutes — possible copy protection",
                label, session_factory,
                dvdbackup_outcome="timed_out",
            )
        active_jobs.unregister(rip_job_id)
        return

    if not result["success"]:
        dvdback_err = _extract_error_message(result.get("log") or "")
        write_log_event(session_factory, "dvdbackup_failed", drive_label=label,
            disc_id=disc_id, outcome="error",
            detail=f"rc={result.get('return_code')}: {dvdback_err}"[:300])
        if makemkv_fallback:
            _append_to_log(
                rip_job_id,
                f"[dvdbackup] Failed (rc={result.get('return_code')})\n[MakeMKV] Falling back to MakeMKV",
                session_factory,
            )
            _set_rip_reason(rip_job_id, "dvdbackup_failed", session_factory)
            _cleanup_scratch_dir(scratch_dir)
            write_log_event(session_factory, "makemkv_fallback", drive_label=label,
                disc_id=disc_id, detail=f"dvdbackup failed (rc={result.get('return_code')})")
            makemkv_start = naive_utcnow()
            result_mkv = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
            if active_jobs.was_rolled_back(rip_job_id):
                active_jobs.unregister(rip_job_id)
                return
            if result_mkv["success"]:
                _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                    dirty=result_mkv.get("dirty", False), dvdbackup_outcome="failed", makemkv_start=makemkv_start)
            else:
                _fail_job_both(rip_job_id, label, f"dvdbackup failed (rc={result.get('return_code')})", result_mkv,
                    scratch_dir, session_factory, disc_id=disc_id, datastore_root=cfg["storage"]["datastore_root"],
                    dvdbackup_outcome="failed", makemkv_start=makemkv_start)
        else:
            _fail_job(rip_job_id, label, result, scratch_dir, session_factory,
                datastore_root=cfg["storage"]["datastore_root"], dvdbackup_outcome="failed")
        active_jobs.unregister(rip_job_id)
        return

    dirty = result.get("dirty", False)

    if dirty and makemkv_fallback:
        dirty_detail = _first_dirty_line(result.get("log") or "")
        write_log_event(session_factory, "dvdbackup_dirty", drive_label=label,
            disc_id=disc_id, outcome="dirty", detail=dirty_detail)
        _append_to_log(
            rip_job_id,
            "[dvdbackup] Completed with read errors (dirty)\n[MakeMKV] Falling back to MakeMKV for a clean rip",
            session_factory,
        )
        _set_rip_reason(rip_job_id, "dirty", session_factory)
        write_log_event(session_factory, "makemkv_fallback", drive_label=label,
            disc_id=disc_id, detail="dvdbackup reported read errors (dirty rip)")
        # Keep scratch_dir until we know if MakeMKV succeeds
        makemkv_start = naive_utcnow()
        result_mkv = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
        if active_jobs.was_rolled_back(rip_job_id):
            _cleanup_scratch_dir(scratch_dir)
            active_jobs.unregister(rip_job_id)
            return
        if result_mkv["success"]:
            _cleanup_scratch_dir(scratch_dir)  # discard dirty dvdbackup content
            _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                dirty=result_mkv.get("dirty", False), dvdbackup_outcome="dirty", makemkv_start=makemkv_start)
        else:
            # MakeMKV also failed — build ISO from dirty dvdbackup content anyway
            mkv_err = _extract_mkv_error_message(result_mkv.get("log") or "MakeMKV failed", result_mkv.get("return_code"))
            write_log_event(session_factory, "makemkv_failed", drive_label=label,
                disc_id=disc_id, outcome="error", detail=mkv_err[:300] if mkv_err else None)
            _append_to_log(
                rip_job_id,
                "[MakeMKV] Also failed — building ISO from dirty dvdbackup content",
                session_factory,
            )
            disc_id_from_building = _mark_building(rip_job_id, label, session_factory)
            if disc_id_from_building is None:
                _cleanup_scratch_dir(scratch_dir)
                active_jobs.unregister(rip_job_id)
                return
            video_ts_parent = str(Path(scratch_dir) / disc_label)
            try:
                mkiso_result = run_mkisofs(video_ts_parent, iso_path, disc_label, fake_rip_mode, rip_job_id, session_factory)
            except Exception:
                logger.exception("Unexpected error running mkisofs fallback for rip job %s", rip_job_id)
                mkiso_result = {"success": False, "log": "Unexpected error — see service logs", "return_code": None}
            if active_jobs.was_rolled_back(rip_job_id):
                _cleanup_scratch_dir(scratch_dir)
                active_jobs.unregister(rip_job_id)
                return
            if mkiso_result["success"] and not fake_rip_mode:
                complete, reason = check_iso_completeness(iso_path, video_ts_parent, disc_size_bytes)
                if not complete:
                    logger.warning("Rip job %s: dirty-fallback ISO incomplete: %s", rip_job_id, reason)
                    _append_to_log(rip_job_id, f"[ISO completeness] FAILED: {reason}", session_factory)
                    write_log_event(session_factory, "dvdbackup_incomplete_iso", drive_label=label,
                        disc_id=disc_id, outcome="error", detail=reason[:300])
                    mkiso_result = {"success": False, "log": f"ISO completeness failed: {reason}", "return_code": None}
            if mkiso_result["success"]:
                _finish_success(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory, dirty=True,
                    dvdbackup_outcome="dirty", makemkv_outcome="failed", makemkv_start=makemkv_start)
            else:
                _fail_job(rip_job_id, label, mkiso_result, scratch_dir, session_factory,
                    datastore_root=cfg["storage"]["datastore_root"],
                    dvdbackup_outcome="dirty", makemkv_outcome="failed", makemkv_start=makemkv_start)
        active_jobs.unregister(rip_job_id)
        return

    # Normal (clean or dirty-without-fallback) dvdbackup path
    disc_id_from_building = _mark_building(rip_job_id, label, session_factory)
    if disc_id_from_building is None:
        active_jobs.unregister(rip_job_id)
        return

    video_ts_parent = str(Path(scratch_dir) / disc_label)

    try:
        mkiso_result = run_mkisofs(video_ts_parent, iso_path, disc_label, fake_rip_mode, rip_job_id, session_factory)
    except Exception:
        logger.exception("Unexpected error running mkisofs for rip job %s", rip_job_id)
        mkiso_result = {"success": False, "log": "Unexpected error — see service logs", "return_code": None}

    if active_jobs.was_rolled_back(rip_job_id):
        logger.info("Rip job %s rolled back during mkisofs — skipping normal completion handling", rip_job_id)
        active_jobs.unregister(rip_job_id)
        return

    if mkiso_result["success"] and not fake_rip_mode:
        complete, reason = check_iso_completeness(iso_path, video_ts_parent, disc_size_bytes)
        if not complete:
            logger.warning("Rip job %s: ISO completeness check failed: %s", rip_job_id, reason)
            _append_to_log(rip_job_id, f"[ISO completeness] FAILED: {reason}", session_factory)
            write_log_event(session_factory, "dvdbackup_incomplete_iso", drive_label=label,
                disc_id=disc_id, outcome="error", detail=reason[:300])
            mkiso_result = {"success": False, "log": f"ISO completeness failed: {reason}", "return_code": None}

    if mkiso_result["success"]:
        _finish_success(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory, dirty,
            dvdbackup_outcome="dirty" if dirty else "clean")
    elif makemkv_fallback:
        # dvdbackup succeeded but mkisofs failed (e.g. VTS_02_0.IFO corrupted by
        # structure protection). Fall back to MakeMKV backup from disc directly.
        mkiso_err = _extract_error_message(mkiso_result.get("log") or "")
        write_log_event(session_factory, "makemkv_fallback", drive_label=label,
            disc_id=disc_id,
            detail=f"mkisofs failed after dvdbackup ({mkiso_err[:200] if mkiso_err else 'rc=' + str(mkiso_result.get('return_code'))})")
        _append_to_log(
            rip_job_id,
            f"[mkisofs] Failed (rc={mkiso_result.get('return_code')})\n[MakeMKV] Falling back to MakeMKV",
            session_factory,
        )
        _set_rip_reason(rip_job_id, "dvdbackup_failed", session_factory)
        _cleanup_scratch_dir(scratch_dir)
        makemkv_start = naive_utcnow()
        result_mkv = run_makemkv(device_path, iso_path, rip_job_id, session_factory)
        if active_jobs.was_rolled_back(rip_job_id):
            active_jobs.unregister(rip_job_id)
            return
        if result_mkv["success"]:
            _finish_success_makemkv(rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory,
                dirty=result_mkv.get("dirty", False),
                dvdbackup_outcome="dirty" if dirty else "clean",
                makemkv_start=makemkv_start)
        else:
            _fail_job_both(rip_job_id, label, f"mkisofs failed (rc={mkiso_result.get('return_code')})", result_mkv,
                scratch_dir, session_factory, disc_id=disc_id, datastore_root=cfg["storage"]["datastore_root"],
                dvdbackup_outcome="dirty" if dirty else "clean", makemkv_start=makemkv_start)
    else:
        _fail_job(rip_job_id, label, mkiso_result, scratch_dir, session_factory,
            datastore_root=cfg["storage"]["datastore_root"],
            dvdbackup_outcome="dirty" if dirty else "clean")

    active_jobs.unregister(rip_job_id)


def _mark_building(rip_job_id, label, session_factory):
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            logger.warning("RipJob %s vanished before mkisofs step", rip_job_id)
            return None
        disc = rip_job.disc
        if disc is None:
            logger.warning("RipJob %s has no disc - skipping mkisofs step", rip_job_id)
            return None
        disc.status = DiscStatus.building
        session.commit()
        logger.info("Rip job %s (%s) entering building phase", rip_job_id, label)
        return disc.id
    finally:
        session.close()


def _finish_success(
    rip_job_id, label, disc_id, iso_dir, cfg, scratch_dir, session_factory, dirty: bool,
    dvdbackup_outcome: str = "clean",
    makemkv_outcome: str = "not_run",
    makemkv_start: datetime | None = None,
) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = session.get(Disc, disc_id)
        if rip_job is None or disc is None:
            logger.warning("RipJob %s or disc %s vanished before final completion", rip_job_id, disc_id)
            return

        relative_path = str(iso_dir.relative_to(Path(cfg["storage"]["datastore_root"])))

        disc.raw_path = relative_path
        disc.ripped_at = naive_utcnow()
        if disc.drive is not None and disc.drive.physical_drive is not None:
            disc.ripped_in_region = disc.drive.physical_drive.region

        disc_label = disc.volume_label or f"disc_{disc.id}"
        iso_path = str(iso_dir / f"{disc_label}.iso")
        original_region = patch_region_if_needed(iso_path, disc.id)
        if original_region is not None:
            disc.ripped_in_region = f"0x{original_region:02X}"

        # When compute_dvd_id failed at insertion (fingerprint=None), try again
        # from the resulting ISO — it's more reliable than the live device.
        if disc.disc_fingerprint is None and os.path.isfile(iso_path):
            computed_fp = compute_dvd_id(iso_path)
            if computed_fp:
                disc.disc_fingerprint = computed_fp
                other = session.scalar(
                    select(Disc).where(
                        Disc.disc_fingerprint == computed_fp,
                        Disc.id != disc_id,
                    ).limit(1)
                )
                if other is not None:
                    disc.possible_duplicate_of_id = other.id
                    if other.possible_duplicate_of_id is None:
                        other.possible_duplicate_of_id = disc_id
                    logger.warning(
                        "Post-rip fingerprint %r matches existing disc #%s — "
                        "both flagged as possible duplicates (Audit tab)",
                        computed_fp, other.id,
                    )

        new_unreadable = _parse_dvdbackup_unreadable_bytes(rip_job.log)
        # Compute main-title loss before keep-best so the comparison can use it.
        new_main_title: "int | None" = None
        if dirty and rip_job.log:
            disc_label_for_analysis = disc.volume_label or f"disc_{disc_id}"
            new_main_title = _compute_main_title_loss_dvdbackup(
                rip_job.log, scratch_dir, disc_label_for_analysis,
            )

        replace = _should_replace(session, disc, dirty, new_unreadable, new_main_title)

        if replace:
            # dirty -> flag for a re-rip next time this disc is reinserted
            # (main.py's detection dedup checks needs_rerip). clean -> clear
            # any prior dirty flag, e.g. this is a re-rip that's now succeeded.
            disc.rip_quality = "dirty" if dirty else "clean"
            disc.needs_rerip = dirty
            disc.error_message = None  # clear any error from a previous failed attempt
            disc.status = DiscStatus.ripped
            disc.installed_rip_job_id = rip_job.id
        else:
            # Existing result is better than this dirty rip — keep it.
            logger.info(
                "Rip job %s: keeping existing result for disc #%s "
                "(new dirty=%s bytes, existing was better)",
                rip_job_id, disc_id, new_unreadable,
            )
            disc.status = DiscStatus.ripped

        rip_job.status = JobStatus.done
        rip_job.completed_at = naive_utcnow()
        rip_job.outcome = "dirty" if dirty else "clean"
        rip_job.dvdbackup_outcome = dvdbackup_outcome
        rip_job.makemkv_outcome = makemkv_outcome
        if rip_job.started_at:
            end_of_dvdbackup = makemkv_start or rip_job.completed_at
            rip_job.dvdbackup_seconds = (end_of_dvdbackup - rip_job.started_at).total_seconds()
        if makemkv_start and rip_job.completed_at:
            rip_job.makemkv_seconds = (rip_job.completed_at - makemkv_start).total_seconds()
        try:
            rip_job.iso_size_bytes = os.path.getsize(iso_path)
        except OSError:
            pass
        rip_job.unreadable_bytes = new_unreadable
        rip_job.main_title_unreadable_bytes = new_main_title

        session.commit()
        logger.info(
            "Rip job %s (%s) completed successfully - ISO at %s (rip_quality=%s)",
            rip_job_id, label, relative_path, disc.rip_quality,
        )

        datastore_root = cfg["storage"]["datastore_root"]
        n_inv, n_running = invalidate_encode_jobs_for_rerip(session, disc_id, datastore_root)
        if n_inv:
            logger.info(
                "Invalidated %d encode job(s) for disc #%s (%d were running)",
                n_inv, disc_id, n_running,
            )
            write_log_event(session_factory, "encodes_invalidated", drive_label=label,
                disc_id=disc_id, working_title=disc.temp_name,
                outcome=f"{n_inv} jobs invalidated")

        # Case (b): name was confirmed during the rip; lock triggers now that
        # status is ripped. Rename before encode jobs are created so the encoder
        # finds the final filename immediately.
        if disc.name_confirmed and disc.type == DiscType.dvd:
            rename_iso_at_lock(disc_id, disc.temp_name, disc.raw_path, datastore_root)

        try:
            n = create_encode_jobs(session, disc_id, "dvd")
            if n:
                logger.info("Queued %d encode job(s) for disc #%s", n, disc_id)
        except Exception:
            logger.exception("Failed to create encode jobs for disc #%s - rip completion stands", disc_id)

        elapsed = (rip_job.completed_at - rip_job.started_at).total_seconds() if rip_job.started_at else None
        write_log_event(session_factory, "rip_completed", drive_label=label, disc_id=disc_id,
            working_title=disc.temp_name, outcome=disc.rip_quality, elapsed_seconds=elapsed)
    finally:
        session.close()
        _cleanup_scratch_dir(scratch_dir)


def _should_replace(
    session, disc, dirty: bool,
    new_unreadable_bytes, new_main_title_bytes=None,
) -> bool:
    """Keep-best ranking: Clean > Rescued ≥ Dirty > Failed.

    Returns True if the new rip should replace the disc's current installed rip.

    Dirty-vs-Dirty: replace only when the new rip has strictly fewer unreadable
    bytes than the installed dirty rip.  If both have main_title_unreadable_bytes,
    use that figure instead (a smaller main-title loss is more important than
    overall padding count).

    Dirty-vs-Rescued: replace only when the new rip has strictly fewer bytes
    than the ddrescue run that produced the installed rescue ISO.

    Clean always replaces everything.
    Non-dirty/non-rescued discs (None, failed, …) always accept a new rip.
    """
    if disc.rip_quality == "dirty":
        if not dirty:
            return True  # clean always beats dirty
        # Dirty vs dirty: only replace with strictly fewer bytes.
        if new_unreadable_bytes is None:
            return False
        installed_job = _get_installed_rip_job(session, disc)
        if installed_job is None or installed_job.unreadable_bytes is None:
            return False
        # Prefer main-title comparison when both sides have the figure.
        if (new_main_title_bytes is not None
                and installed_job.main_title_unreadable_bytes is not None):
            return new_main_title_bytes < installed_job.main_title_unreadable_bytes
        return new_unreadable_bytes < installed_job.unreadable_bytes

    if disc.rip_quality != "rescued":
        return True
    if not dirty:
        return True  # clean beats rescued
    # Dirty vs rescued: replace only if strictly fewer bytes lost than the rescue ISO.
    if new_unreadable_bytes is None:
        return False
    # The installed rescue ISO was produced by the most recent done
    # make_iso_and_replace run.  The ddrescue run that fed it is the most
    # recent ddrescue run created *before* that make_iso run started — not
    # simply the most recent ddrescue run overall, which may be a later
    # attempt that was never turned into an ISO.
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
    if make_iso_run is None:
        return False
    rescue_run = session.scalars(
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
    if rescue_run is None:
        return False
    return new_unreadable_bytes < rescue_run.ddrescue_unreadable_bytes


def _get_installed_rip_job(session, disc):
    """Return the RipJob that produced the disc's installed ISO, or None."""
    if disc.installed_rip_job_id is not None:
        return session.get(RipJob, disc.installed_rip_job_id)
    # Fallback for discs without installed_rip_job_id (pre-backfill): most
    # recent done job whose outcome matches the current quality.
    return session.scalars(
        select(RipJob)
        .where(
            RipJob.disc_id == disc.id,
            RipJob.status == JobStatus.done,
            RipJob.outcome == disc.rip_quality,
        )
        .order_by(RipJob.created_at.desc())
        .limit(1)
    ).first()


def _dirty_iso_exists(disc, datastore_root: str) -> bool:
    """Return True if the disc's ISO file is present on disk."""
    disc_label = disc.volume_label or f"disc_{disc.id}"
    from pathlib import Path as _Path
    iso_path = _Path(datastore_root) / disc.raw_path / f"{disc_label}.iso"
    return iso_path.is_file()


def _restore_disc_status(session, disc, datastore_root: str | None = None) -> None:
    """Set disc.status after a failed rip, keeping any usable prior result.

    DVD: prior ISO file still on disk → ripped/done (depending on encode state).
    CD: at least one good/imperfect track → ripped/done.
    Fallback: infer from the most recent completed rip job.

    Preserves DiscStatus.done: if all existing encode jobs are in a terminal-good
    state (done), the disc was fully encoded before the re-rip attempt and must
    return to done — not ripped — so encoding is not re-triggered.

    Used by _fail_job, _fail_cd_job, and _repair_stuck_ripping_discs.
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


def _ripped_or_done(session, disc) -> DiscStatus:
    """Return DiscStatus.done if all encode jobs for the disc are complete,
    DiscStatus.ripped otherwise.  Prevents a failed re-rip from resetting a
    fully-encoded disc back to ripped and triggering duplicate encode jobs.
    """
    encode_jobs = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    if encode_jobs and all(ej.status == JobStatus.done for ej in encode_jobs):
        return DiscStatus.done
    return DiscStatus.ripped


def _fail_job(
    rip_job_id, label, result, scratch_dir, session_factory,
    error_override: str | None = None,
    datastore_root: str | None = None,
    dvdbackup_outcome: str | None = None,
    makemkv_outcome: str | None = None,
    makemkv_start: datetime | None = None,
) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            logger.warning("RipJob %s vanished before error handling", rip_job_id)
            return
        disc = rip_job.disc

        rip_job.status = JobStatus.error
        rip_job.completed_at = naive_utcnow()
        error_message = error_override or _extract_error_message(result.get("log") or "")
        rip_job.error_message = error_message
        rip_job.outcome = "failed"
        rip_job.dvdbackup_outcome = dvdbackup_outcome
        rip_job.makemkv_outcome = makemkv_outcome
        if rip_job.started_at:
            end_of_dvdbackup = makemkv_start or rip_job.completed_at
            if dvdbackup_outcome and dvdbackup_outcome != "not_run":
                rip_job.dvdbackup_seconds = (end_of_dvdbackup - rip_job.started_at).total_seconds()
        if makemkv_start and rip_job.completed_at:
            rip_job.makemkv_seconds = (rip_job.completed_at - makemkv_start).total_seconds()
        if disc is not None:
            # Determine whether a usable ISO from a prior rip survives on disk.
            has_prior_iso = (
                disc.rip_quality in ("clean", "dirty", "rescued")
                and disc.raw_path is not None
                and datastore_root is not None
                and _dirty_iso_exists(disc, datastore_root)
            )
            if has_prior_iso:
                logger.info(
                    "Re-rip of disc #%s failed but prior %s ISO exists — restoring ripped/%s status",
                    disc.id, disc.rip_quality, disc.rip_quality,
                )
            else:
                if disc.rip_quality in ("dirty", "rescued"):
                    disc.rip_quality = None  # no usable ISO; clear stale quality flag
                # Remove the raw dir if it was left empty (no usable ISO produced).
                # Never remove a non-empty dir — it may hold a partial ISO worth inspecting.
                if datastore_root is not None:
                    _remove_empty_raw_dir(disc.id, datastore_root)
            _restore_disc_status(session, disc, datastore_root)

        session.commit()
        logger.warning("Rip job %s (%s) failed: %s", rip_job_id, label, error_message)

        elapsed = (rip_job.completed_at - rip_job.started_at).total_seconds() if rip_job.started_at else None
        write_log_event(session_factory, "rip_failed", drive_label=label,
            disc_id=disc.id if disc else None,
            working_title=disc.temp_name if disc else None,
            outcome="error", elapsed_seconds=elapsed)
    finally:
        session.close()
        _cleanup_scratch_dir(scratch_dir)


# ---------------------------------------------------------------------------
# CD: one job processes all tracks needing a rip, sequentially (one drive
# can only read one track at a time anyway) - no separate build step.
# ---------------------------------------------------------------------------

_NEEDS_RIP_TRACK_QUALITIES = (None, RipQuality.imperfect, RipQuality.failed)
_QUALITY_RANK = {None: 0, RipQuality.failed: 1, RipQuality.imperfect: 2, RipQuality.good: 3}


def _disc_still_on_drive(disc_id, expected_drive_id, session_factory) -> bool:
    session = session_factory()
    try:
        disc = session.get(Disc, disc_id)
        return disc is not None and disc.drive_id == expected_drive_id
    finally:
        session.close()


def _run_cd_job(rip_job_id, device_path, fake_rip_mode, label, cfg, inject_dirty, session_factory) -> None:
    try:
        _run_cd_job_inner(rip_job_id, device_path, fake_rip_mode, label, cfg, inject_dirty, session_factory)
    except Exception:
        logger.exception("Unexpected error in CD rip job %s — marking as error", rip_job_id)
        _set_job_launch_error(rip_job_id, "Unexpected error — see service logs", session_factory)
        active_jobs.unregister(rip_job_id)


def _run_cd_job_inner(rip_job_id, device_path, fake_rip_mode, label, cfg, inject_dirty, session_factory) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            logger.warning("RipJob %s vanished before CD job started", rip_job_id)
            return
        disc = rip_job.disc
        if disc is None:
            logger.warning("RipJob %s has no disc - aborting CD job", rip_job_id)
            rip_job.status = JobStatus.error
            rip_job.outcome = "failed"
            rip_job.completed_at = naive_utcnow()
            rip_job.error_message = "No disc associated with job at launch"
            session.commit()
            active_jobs.unregister(rip_job_id)
            return
        disc_id = disc.id
        expected_fp = disc.disc_fingerprint
        working_title = disc.temp_name
        expected_drive_id = rip_job.drive_id
    finally:
        session.close()

    # Rule 4: abort if the disc in the drive doesn't match this job's disc.
    if not _check_cd_fingerprint_match(rip_job_id, device_path, disc_id, expected_fp, session_factory):
        active_jobs.unregister(rip_job_id)
        return

    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = rip_job.disc if rip_job else None
        if disc is None:
            logger.warning("RipJob %s vanished after fingerprint check - aborting CD job", rip_job_id)
            if rip_job is not None and rip_job.status == JobStatus.running:
                rip_job.status = JobStatus.error
                rip_job.outcome = "failed"
                rip_job.completed_at = naive_utcnow()
                rip_job.error_message = "Disc row vanished after fingerprint check"
                session.commit()
            active_jobs.unregister(rip_job_id)
            return

        # Fresh disc: every track has rip_quality=None, so all of them
        # need ripping. Re-rip of a dirty disc: only the imperfect/failed
        # ones do - already-"good" tracks are left untouched.
        pending = sorted(
            (t for t in disc.tracks if t.rip_quality in _NEEDS_RIP_TRACK_QUALITIES),
            key=lambda t: t.track_number,
        )
        track_numbers = [t.track_number for t in pending]
        track_durations = {t.track_number: t.duration_seconds for t in pending}

        cd_dir = get_store_path(cfg, "cd_store", "raw", str(disc_id))
        disc.raw_path = str(cd_dir.relative_to(Path(cfg["storage"]["datastore_root"])))
        session.commit()
    finally:
        session.close()

    # Phase 1 (ripping): cdparanoia writes WAVs to a per-disc scratch
    # subdirectory. Phase 2 (building): move them to NFS after all tracks
    # succeed, so the NFS destination is never left in a partial state.
    scratch_subdir = Path(cfg["storage"]["scratch_dir"]) / str(disc_id)
    os.makedirs(scratch_subdir, exist_ok=True)

    track_timeout_seconds = int(cfg.get("cd", {}).get("track_timeout_seconds", 600))

    total = len(track_numbers)
    if total == 0:
        logger.warning("RipJob %s (disc %s) has no tracks needing a rip - nothing to do", rip_job_id, disc_id)
        _cleanup_scratch_dir(str(scratch_subdir))
        _finish_cd_job(rip_job_id, label, disc_id, session_factory, cfg=cfg)
        active_jobs.unregister(rip_job_id)
        return

    ripped_in_this_run = []   # track numbers successfully ripped this pass, to move to NFS

    for index, track_number in enumerate(track_numbers, start=1):
        scratch_path = str(scratch_subdir / f"track{track_number:02d}.cdda.wav")
        stage_label = f"Track {index}/{total}"
        # fake_dirty_mode simulates several bad tracks on a disc, not a
        # wholly unreadable one - every odd-numbered track gets it, so
        # the selective re-rip logic gets exercised against more than
        # just a single bad track.
        inject_dirty_this_track = inject_dirty and track_number % 2 == 1

        track_start = naive_utcnow()
        write_log_event(session_factory, "track_started", drive_label=label, disc_id=disc_id,
            working_title=working_title, track_number=track_number)
        _update_rip_job_progress(rip_job_id, 0, stage_label, session_factory)

        try:
            result = run_cdparanoia(
                device_path, track_number, scratch_path, track_durations.get(track_number), stage_label,
                fake_rip_mode, rip_job_id, session_factory, inject_dirty=inject_dirty_this_track,
                track_timeout_seconds=track_timeout_seconds,
            )
        except Exception:
            logger.exception("Unexpected error ripping track %s for rip job %s", track_number, rip_job_id)
            result = {"success": False, "log": "Unexpected error - see service logs", "return_code": None}

        if active_jobs.was_rolled_back(rip_job_id):
            logger.info(
                "Rip job %s was rolled back externally during track %s - skipping normal completion handling",
                rip_job_id, track_number,
            )
            _cleanup_scratch_dir(str(scratch_subdir))
            active_jobs.unregister(rip_job_id)
            return

        # A single bad/scratched track is normal and shouldn't stop the
        # rest of the disc - only return_code=None (process never even
        # ran: rolled back, or couldn't launch) suggests a deeper
        # drive/device problem worth aborting the whole disc for.
        hard_failure = not result["success"] and result.get("return_code") is None
        improved = _record_track_result(disc_id, track_number, result, label, session_factory)

        if result["success"] and improved:
            ripped_in_this_run.append(track_number)

        track_outcome = ("imperfect" if result.get("dirty") else "good") if result["success"] else "failed"
        track_elapsed = (naive_utcnow() - track_start).total_seconds()
        write_log_event(session_factory, "track_completed", drive_label=label, disc_id=disc_id,
            working_title=working_title, track_number=track_number,
            outcome=track_outcome, elapsed_seconds=track_elapsed)


    # Phase 2 (building): move ripped WAVs from scratch to their final NFS
    # location. The disc shows "building" while the move is in progress.
    _mark_cd_building(rip_job_id, label)
    if not _disc_still_on_drive(disc_id, expected_drive_id, session_factory):
        logger.warning(
            "Disc #%s removed from drive during ripping phase - completing WAV move to NFS anyway",
            disc_id,
        )
    total_to_move = len(ripped_in_this_run)
    logger.info("Moving %d WAV file(s) to NFS for disc #%s (%s)", total_to_move, disc_id, label)
    _update_rip_job_progress(rip_job_id, 0, "Moving tracks to library", session_factory)
    moved_count = 0
    try:
        os.makedirs(str(cd_dir), exist_ok=True)
        for track_number in ripped_in_this_run:
            shutil.move(
                str(scratch_subdir / f"track{track_number:02d}.cdda.wav"),
                str(cd_dir / f"track{track_number:02d}.wav"),
            )
            moved_count += 1
            _update_rip_job_progress(
                rip_job_id,
                int(moved_count / total_to_move * 100),
                f"Moving track {moved_count} of {total_to_move}",
                session_factory,
            )
    except Exception:
        logger.exception("Failed to move WAV files to NFS for disc #%s (%s)", disc_id, label)
        _fail_cd_job(rip_job_id, label, disc_id,
            {"log": "Failed to move WAV files to NFS - see service logs", "return_code": 1},
            session_factory)
        _cleanup_scratch_dir(str(scratch_subdir))
        active_jobs.unregister(rip_job_id)
        return

    _cleanup_scratch_dir(str(scratch_subdir))
    _finish_cd_job(rip_job_id, label, disc_id, session_factory, ripped_track_numbers=ripped_in_this_run, cfg=cfg)
    active_jobs.unregister(rip_job_id)


def _update_rip_job_progress(rip_job_id, percent: int, stage: str, session_factory) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is not None:
            rip_job.progress_percent = percent
            rip_job.progress_stage = stage
            rip_job.progress_updated_at = naive_utcnow()
            session.commit()
    finally:
        session.close()


def _mark_cd_building(rip_job_id, label) -> None:
    # CDs keep 'ripping' status through the WAV-move phase; 'building' is
    # DVD-only (constructing the ISO).  No DB change needed here.
    logger.info("CD rip job %s (%s) entering building phase (moving WAVs to NFS)", rip_job_id, label)


def _record_track_result(disc_id, track_number, result, label, session_factory) -> bool:
    """Record the rip result for one track. Returns True if quality improved (keep new WAV)."""
    session = session_factory()
    try:
        track = session.scalars(
            select(CDTrack).where(CDTrack.disc_id == disc_id, CDTrack.track_number == track_number)
        ).first()
        if track is None:
            logger.warning("CDTrack %s for disc %s vanished - skipping result recording", track_number, disc_id)
            return False

        new_quality = (RipQuality.imperfect if result.get("dirty") else RipQuality.good) if result["success"] else RipQuality.failed
        old_quality = track.rip_quality
        old_rank = _QUALITY_RANK.get(old_quality, 0)
        new_rank = _QUALITY_RANK.get(new_quality, 0)

        if old_quality is not None and new_rank <= old_rank:
            logger.info(
                "Track %s for disc %s (%s) -> new %s not better than existing %s, keeping existing",
                track_number, disc_id, label, new_quality.value, old_quality.value,
            )
            return False

        track.rip_log = result.get("log")
        track.rip_quality = new_quality
        if result["success"]:
            track.wav_filename = f"track{track_number:02d}.wav"

        if track.rip_quality in (RipQuality.imperfect, RipQuality.failed):
            disc = session.get(Disc, disc_id)
            if disc and disc.rip_quality != "dirty":
                disc.rip_quality = "dirty"
                disc.needs_rerip = True

        session.commit()
        logger.info(
            "Track %s for disc %s (%s) -> %s", track_number, disc_id, label, track.rip_quality.value,
        )
        return True
    finally:
        session.close()


def _finish_cd_job(rip_job_id, label, disc_id, session_factory, ripped_track_numbers=(), cfg=None) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        disc = session.get(Disc, disc_id)
        if rip_job is None or disc is None:
            logger.warning("RipJob %s or disc %s vanished before final CD completion", rip_job_id, disc_id)
            return

        # "Clean" only if every track, across all attempts (not just the
        # ones processed in this run), is currently "good".
        any_bad = any(t.rip_quality in (RipQuality.imperfect, RipQuality.failed) for t in disc.tracks)
        disc.rip_quality = "dirty" if any_bad else "clean"
        disc.needs_rerip = any_bad
        disc.ripped_at = naive_utcnow()
        has_usable = any(t.rip_quality in (RipQuality.good, RipQuality.imperfect) for t in disc.tracks)
        if not has_usable and disc.tracks:
            disc.status = DiscStatus.error
        else:
            disc.status = DiscStatus.ripped  # CDs never use identifying; queue filters by album_title/name_confirmed

        rip_job.status = JobStatus.done
        rip_job.completed_at = naive_utcnow()
        rip_job.outcome = disc.rip_quality  # "clean" or "dirty"
        rip_job.dvdbackup_outcome = "not_run"
        rip_job.makemkv_outcome = "not_run"

        session.commit()
        logger.info(
            "CD rip job %s (%s) completed - disc #%s rip_quality=%s",
            rip_job_id, label, disc_id, disc.rip_quality,
        )

        if cfg and ripped_track_numbers:
            datastore_root = cfg["storage"]["datastore_root"]
            ripped_set = set(ripped_track_numbers)
            # Supersede encodes for any track whose quality improved (good or imperfect).
            # failed→imperfect gains usable audio so must get fresh encode jobs.
            # Tracks not in ripped_set had no improvement this run; leave their encodes alone.
            improved_ids = [t.id for t in disc.tracks
                            if t.track_number in ripped_set
                            and t.rip_quality in (RipQuality.good, RipQuality.imperfect)]
            n_inv, n_running = invalidate_encode_jobs_for_rerip(
                session, disc_id, datastore_root, track_ids=improved_ids,
            )
            if n_inv:
                logger.info(
                    "Invalidated %d encode job(s) for disc #%s (%d were running)",
                    n_inv, disc_id, n_running,
                )
                write_log_event(session_factory, "encodes_invalidated", drive_label=label,
                    disc_id=disc_id, working_title=disc.temp_name,
                    outcome=f"{n_inv} jobs invalidated")

        try:
            n = create_encode_jobs(session, disc_id, "cd")
            if n:
                logger.info("Queued %d encode job(s) for disc #%s", n, disc_id)
        except Exception:
            logger.exception("Failed to create encode jobs for disc #%s - rip completion stands", disc_id)

        elapsed = (rip_job.completed_at - rip_job.started_at).total_seconds() if rip_job.started_at else None
        write_log_event(session_factory, "rip_completed", drive_label=label, disc_id=disc_id,
            working_title=disc.temp_name, outcome=disc.rip_quality, elapsed_seconds=elapsed)
    finally:
        session.close()


def _fail_cd_job(rip_job_id, label, disc_id, result, session_factory) -> None:
    session = session_factory()
    try:
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is None:
            logger.warning("RipJob %s vanished before CD error handling", rip_job_id)
            return
        disc = rip_job.disc

        rip_job.status = JobStatus.error
        rip_job.completed_at = naive_utcnow()
        error_message = _extract_error_message(result.get("log") or "")
        rip_job.error_message = error_message
        rip_job.outcome = "failed"
        rip_job.dvdbackup_outcome = "not_run"
        rip_job.makemkv_outcome = "not_run"
        if disc is not None:
            _restore_disc_status(session, disc)

        session.commit()
        logger.warning(
            "CD rip job %s (%s) aborted - drive/device problem, not just a bad track: %s",
            rip_job_id, label, error_message,
        )

        elapsed = (rip_job.completed_at - rip_job.started_at).total_seconds() if rip_job.started_at else None
        write_log_event(session_factory, "rip_failed", drive_label=label, disc_id=disc_id,
            working_title=disc.temp_name if disc else None,
            outcome="error", elapsed_seconds=elapsed)
    finally:
        session.close()


def _first_dirty_line(log_text: str) -> str | None:
    """Return the first dvdbackup output line that looks like a read error."""
    _dirty_re = re.compile(r"error reading|padding\s+\d+\s+blocks", re.IGNORECASE)
    for line in log_text.splitlines():
        if _dirty_re.search(line):
            return line.strip()[:200]
    return None


def _parse_dvdbackup_unreadable_bytes(log: str | None) -> int | None:
    """Sum N×2048 for each 'padding N blocks' line in a dvdbackup log.

    Returns 0 when the log has no padding lines (fully clean read).
    Returns None when log is absent or on any parse error (never raises).
    """
    if not log:
        return None
    try:
        _padding_re = re.compile(r"padding\s+(\d+)\s+blocks", re.IGNORECASE)
        total = sum(int(m.group(1)) for m in _padding_re.finditer(log))
        return total * 2048
    except Exception:
        logger.warning("Failed to parse dvdbackup unreadable bytes", exc_info=True)
        return None


def _extract_mkv_error_message(log_text: str, return_code) -> str:
    """Extract the meaningful error from a MakeMKV log.

    Skips harmless expected MSG lines (scrambled sector / authentication /
    work-around).  Returns: "Backup failed; <last error msg>; rc=N".
    """
    backup_failed = bool(_MKV_BACKUP_FAILED_RE.search(log_text))
    last_error_msg: str | None = None
    for line in log_text.splitlines():
        m = _MKV_MSG_TEXT_RE.match(line)
        if not m:
            continue
        text = m.group(1)
        if _MKV_ERR_KW_RE.search(text) and not _MKV_HARMLESS_RE.search(text):
            last_error_msg = text
    parts: list[str] = []
    if backup_failed:
        parts.append("Backup failed")
    # avoid duplicating "Backup failed" if the last MSG is exactly that text
    if last_error_msg and last_error_msg.lower().rstrip(". ") != "backup failed":
        parts.append(last_error_msg)
    if return_code is not None:
        parts.append(f"rc={return_code}")
    if parts:
        return "; ".join(parts)
    return log_text[-300:].strip() or "MakeMKV failed"


def _extract_error_message(log_text: str) -> str:
    for line in log_text.splitlines():
        if "error" in line.lower():
            return line.strip()
    return log_text[-500:].strip()


def _cleanup_scratch_dir(scratch_dir: str) -> None:
    try:
        if os.path.isdir(scratch_dir):
            shutil.rmtree(scratch_dir)
    except OSError:
        logger.warning("Failed to clean up scratch dir %s", scratch_dir, exc_info=True)


def _remove_empty_raw_dir(disc_id: int, datastore_root: str) -> None:
    """Remove dvd_store/raw/<disc_id> if it exists and contains no files.

    Called when a rip fails with no usable ISO.  Non-empty dirs are left
    alone — they may hold a partial ISO worth manual inspection.
    """
    raw_dir = Path(datastore_root) / "dvd_store" / "raw" / str(disc_id)
    if not raw_dir.is_dir():
        return
    if any(f for f in raw_dir.rglob("*") if f.is_file()):
        return
    try:
        shutil.rmtree(raw_dir)
        logger.info("Removed empty raw dir for failed disc #%s", disc_id)
    except OSError as e:
        logger.warning("Could not remove empty raw dir %s: %s", raw_dir, e)
