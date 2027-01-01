"""
Encoder service entry point.

Run with (from the project root, venv active):
    DISCRIPPER_ENV=dev python3 -m encoder_service.main

Polls encode_jobs for queued work, respects dvd_encoding_enabled /
cd_encoding_enabled and max_dvd_encoders / max_cd_encoders settings,
and enforces dependency ordering (a job whose profile depends_on another
profile is not started until that profile's job is done on the same disc).

CD encoding (FLAC via flac, MP3 via ffmpeg/libmp3lame) is implemented.
DVD encoding (ISO → MKV stream copy, then optional preset transcode) is
implemented via HandBrakeCLI.

Uses separate settings keys from ripper_service to avoid collisions:
    encoder_service_status:     "running" | "stopped"
    encoder_service_heartbeat:  ISO timestamp, refreshed every poll
    encoder_service_command:    "" | "exit"
"""

import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, desc, select
from sqlalchemy.orm import sessionmaker

from common.config import load_config, get_db_url
from common.encode_queue import create_encode_jobs, get_next_encode_jobs
from common.models import EncodeJob, EncodeProfile, JobStatus, Setting, naive_utcnow
from encoder_service.cd_encoder import encode_cd_track
from encoder_service.dvd_encoder import encode_dvd_title
from encoder_service.job_rollback import rollback_encode_job
from encoder_service import process_registry

POLL_INTERVAL_SECONDS = 5

_STATUS_KEY = "encoder_service_status"
_HEARTBEAT_KEY = "encoder_service_heartbeat"
_COMMAND_KEY = "encoder_service_command"
_FFMPEG_WARNING_KEY = "encoder_ffmpeg_warning"

_DVD_ENCODING_ENABLED_KEY = "dvd_encoding_enabled"
_CD_ENCODING_ENABLED_KEY = "cd_encoding_enabled"
_MAX_DVD_ENCODERS_KEY = "max_dvd_encoders"
_MAX_CD_ENCODERS_KEY = "max_cd_encoders"
_DEFAULT_MAX_DVD_ENCODERS = 1
_DEFAULT_MAX_CD_ENCODERS = 2

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _check_ffmpeg_h264() -> str | None:
    """Return None if the native h264 decoder is available, else a warning message."""
    import subprocess
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-decoders"],
            capture_output=True, text=True, timeout=15,
        )
        output = result.stdout + result.stderr
        # The native decoder line looks like: " VFS..D h264    H.264 / AVC …"
        # Flag letters vary; match the second whitespace-separated field exactly.
        # libopenh264 is a different codec and cannot handle High-profile streams.
        for line in output.splitlines():
            if line.split()[1:2] == ["h264"]:
                return None
        return "full FFmpeg missing — run scripts/setup_ffmpeg_full.sh"
    except FileNotFoundError:
        return "ffmpeg not found — run scripts/setup_ffmpeg_full.sh"
    except Exception as exc:
        return f"ffmpeg check failed: {exc}"


def _check_datastore_mount(datastore_root: str) -> None:
    if not os.path.isdir(datastore_root):
        logger.critical(
            "FATAL: datastore path does not exist or is not a directory: %s — "
            "check your NFS mount before starting",
            datastore_root,
        )
        sys.exit(1)
    if not os.path.ismount(datastore_root):
        logger.critical(
            "FATAL: datastore path is not a mount point: %s — "
            "NFS may not be mounted",
            datastore_root,
        )
        sys.exit(1)
    logger.info("Datastore mount OK: %s", datastore_root)


def _get_session_factory(cfg: dict) -> sessionmaker:
    engine = create_engine(get_db_url(cfg))
    return sessionmaker(bind=engine)


def _set_setting(session, key: str, value: str) -> None:
    setting = session.get(Setting, key)
    if setting:
        setting.value = value
    else:
        session.add(Setting(key=key, value=value))


def _get_bool(session, key: str, default: bool) -> bool:
    setting = session.get(Setting, key)
    return setting.value == "true" if setting else default


def _get_int(session, key: str, default: int) -> int:
    setting = session.get(Setting, key)
    if setting is None:
        return default
    try:
        return int(setting.value)
    except ValueError:
        return default


def _get_command(session) -> str:
    setting = session.get(Setting, _COMMAND_KEY)
    return setting.value if setting else ""


def _running_job_ids_by_type(session, media_type: str) -> list[int]:
    """Running encode job IDs for media_type, most recently started first."""
    return list(session.scalars(
        select(EncodeJob.id)
        .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
        .where(
            EncodeJob.status == JobStatus.running,
            EncodeProfile.media_type == media_type,
        )
        .order_by(desc(EncodeJob.started_at))
    ).all())


def shutdown(Session: sessionmaker, threads: list | None = None) -> None:
    """
    Kill all running encode subprocesses, wait for worker threads to exit,
    roll back any jobs still marked running in the DB, then mark the service
    stopped.  threads should be the combined list of active CD and DVD
    encoder threads; may be omitted (e.g. on KeyboardInterrupt) in which
    case we rely on daemon-thread cleanup.
    """
    # 1. Kill every registered subprocess immediately.
    process_registry.terminate_all()

    # 2. Wait for worker threads so they finish their DB cleanup before we
    #    do the final rollback scan (avoids a race between the thread's
    #    error-handling write and our status reset).
    if threads:
        for t in threads:
            t.join(timeout=30)

    # 3. Roll back any jobs still marked running (handles crashes / races).
    with Session() as session:
        running_ids = [
            job.id for job in session.scalars(
                select(EncodeJob).where(EncodeJob.status == JobStatus.running)
            ).all()
        ]

    for job_id in running_ids:
        rollback_encode_job(job_id, Session)

    with Session() as session:
        _set_setting(session, _STATUS_KEY, "stopped")
        _set_setting(session, _HEARTBEAT_KEY, datetime.now(timezone.utc).isoformat())
        _set_setting(session, _COMMAND_KEY, "")
        session.commit()

    logger.info("Encoder service shutdown complete")


def run(cfg: dict) -> None:
    _check_datastore_mount(cfg["storage"]["datastore_root"])

    ffmpeg_warning = _check_ffmpeg_h264()
    if ffmpeg_warning:
        logger.error("full FFmpeg missing — run scripts/setup_ffmpeg_full.sh")

    Session = _get_session_factory(cfg)

    # Roll back any stale running jobs left by a previous crashed instance.
    with Session() as session:
        stale = session.scalars(
            select(EncodeJob).where(EncodeJob.status == JobStatus.running)
        ).all()
        if stale:
            logger.warning(
                "%d EncodeJob(s) found 'running' at startup - rolling back to queued",
                len(stale),
            )
            for job in stale:
                job.status = JobStatus.queued
                job.started_at = None
                job.progress_percent = None
                job.progress_stage = None
            session.commit()

        # Close off jobs that were invalidated mid-run but whose subprocess
        # never reported exit (started_at IS NOT NULL, completed_at IS NULL,
        # status=error). This happens when the encoder crashes or is killed
        # between invalidation and the stale-exit handler in encode_dvd_title /
        # encode_cd_track. Without this, create_encode_jobs sees the in-flight
        # signal and permanently blocks the replacement job.
        interrupted = session.scalars(
            select(EncodeJob).where(
                EncodeJob.status == JobStatus.error,
                EncodeJob.started_at.isnot(None),
                EncodeJob.completed_at.is_(None),
            )
        ).all()
        if interrupted:
            logger.warning(
                "%d EncodeJob(s) invalidated mid-run with no subprocess exit - closing off",
                len(interrupted),
            )
            disc_media: dict[int, str] = {}
            for job in interrupted:
                job.completed_at = naive_utcnow()
                if job.output_path:
                    try:
                        os.remove(job.output_path)
                    except FileNotFoundError:
                        pass
                    except Exception:
                        logger.warning("Could not delete stale output %s (job %s)", job.output_path, job.id)
                    try:
                        Path(job.output_path).parent.rmdir()
                    except OSError:
                        pass
                profile = session.get(EncodeProfile, job.profile_id)
                if profile:
                    disc_media[job.disc_id] = profile.media_type
            session.commit()
            for disc_id, media_type in disc_media.items():
                try:
                    create_encode_jobs(session, disc_id, media_type)
                except Exception:
                    logger.exception(
                        "Failed to queue replacement encode jobs for disc #%s at startup", disc_id,
                    )

        _set_setting(session, _STATUS_KEY, "running")
        _set_setting(session, _FFMPEG_WARNING_KEY, ffmpeg_warning or "")
        session.commit()

    logger.info("Encoder service started (env=%s)", cfg["environment"])

    # {job_id: Thread} for each dispatched encode job, keyed by type.
    # Reaped each poll by checking thread.is_alive().
    running_cd_jobs: dict[int, threading.Thread] = {}
    running_dvd_jobs: dict[int, threading.Thread] = {}

    while True:
        try:
            # Reap threads that finished since the last poll.
            finished_cd = [jid for jid, t in running_cd_jobs.items() if not t.is_alive()]
            for jid in finished_cd:
                del running_cd_jobs[jid]

            finished_dvd = [jid for jid, t in running_dvd_jobs.items() if not t.is_alive()]
            for jid in finished_dvd:
                del running_dvd_jobs[jid]

            # Read settings and collect running job IDs for overflow detection.
            with Session() as session:
                dvd_enabled = _get_bool(session, _DVD_ENCODING_ENABLED_KEY, False)
                cd_enabled = _get_bool(session, _CD_ENCODING_ENABLED_KEY, False)
                max_dvd = _get_int(session, _MAX_DVD_ENCODERS_KEY, _DEFAULT_MAX_DVD_ENCODERS)
                max_cd = _get_int(session, _MAX_CD_ENCODERS_KEY, _DEFAULT_MAX_CD_ENCODERS)
                dvd_running_ids = _running_job_ids_by_type(session, "dvd")
                cd_running_ids = _running_job_ids_by_type(session, "cd")

            # Determine which jobs to kill: all when disabled, excess when
            # the limit was decreased below the current running count.
            dvd_to_kill = (
                dvd_running_ids
                if not dvd_enabled
                else dvd_running_ids[:max(0, len(dvd_running_ids) - max_dvd)]
            )
            cd_to_kill = (
                cd_running_ids
                if not cd_enabled
                else cd_running_ids[:max(0, len(cd_running_ids) - max_cd)]
            )

            for job_id in dvd_to_kill:
                reason = "encoding disabled" if not dvd_enabled else "max_dvd_encoders decreased"
                logger.info("Killing DVD encode job %s (%s)", job_id, reason)
                process_registry.kill_dvd(job_id)
                running_dvd_jobs.pop(job_id, None)
                rollback_encode_job(job_id, Session)

            for job_id in cd_to_kill:
                reason = "encoding disabled" if not cd_enabled else "max_cd_encoders decreased"
                logger.info("Killing CD encode job %s (%s)", job_id, reason)
                process_registry.kill_cd(job_id)
                running_cd_jobs.pop(job_id, None)
                rollback_encode_job(job_id, Session)

            # Start new jobs up to the current limits.
            with Session() as session:
                # --- CD encoding ---
                if cd_enabled:
                    slots_free = max_cd - len(running_cd_jobs)
                    if slots_free > 0:
                        cd_jobs = get_next_encode_jobs(
                            session, "cd", slots_free, list(running_cd_jobs.keys())
                        )
                        for job in cd_jobs:
                            if job.id in running_cd_jobs:
                                logger.warning(
                                    "CD encode job %s already tracked - skipping duplicate spawn",
                                    job.id,
                                )
                                continue
                            thread = threading.Thread(
                                target=encode_cd_track,
                                args=(job.id, Session),
                                daemon=True,
                            )
                            thread.start()
                            running_cd_jobs[job.id] = thread
                            logger.info(
                                "Started CD encode job %s (disc #%s, track_id=%s, profile_id=%s)",
                                job.id, job.disc_id, job.track_id, job.profile_id,
                            )

                # --- DVD encoding ---
                if dvd_enabled:
                    slots_free = max_dvd - len(running_dvd_jobs)
                    if slots_free > 0:
                        dvd_jobs = get_next_encode_jobs(
                            session, "dvd", slots_free, list(running_dvd_jobs.keys())
                        )
                        for job in dvd_jobs:
                            thread = threading.Thread(
                                target=encode_dvd_title,
                                args=(job.id, Session),
                                daemon=True,
                            )
                            thread.start()
                            running_dvd_jobs[job.id] = thread
                            logger.info(
                                "Started DVD encode job %s (disc #%s, profile_id=%s)",
                                job.id, job.disc_id, job.profile_id,
                            )

            with Session() as session:
                _set_setting(session, _HEARTBEAT_KEY, datetime.now(timezone.utc).isoformat())
                _set_setting(session, _STATUS_KEY, "running")
                session.commit()
                command = _get_command(session)

            if command == "exit":
                logger.info("Received exit command - shutting down")
                all_threads = list(running_cd_jobs.values()) + list(running_dvd_jobs.values())
                shutdown(Session, all_threads)
                return

        except Exception:
            logger.exception("Error during encoder poll iteration - continuing")

        time.sleep(POLL_INTERVAL_SECONDS)


def main() -> None:
    cfg = load_config(os.environ.get("DISCRIPPER_ENV"))
    try:
        run(cfg)
    except KeyboardInterrupt:
        logger.info("Encoder service stopping (KeyboardInterrupt)")
        shutdown(_get_session_factory(cfg))


if __name__ == "__main__":
    main()
