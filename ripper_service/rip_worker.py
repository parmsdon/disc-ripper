"""
DVD/CD rip execution - runs dvdbackup+mkisofs or cdparanoia (or their
fake_rip_mode stand-ins) and streams progress back into the owning
rip_jobs row.

Blocking by design: the caller (job_starter.py) runs each of these in
its own background thread, so blocking here doesn't stall the main poll
loop.
"""

import logging
import os
import pty
import re
import select
import string
import struct
import subprocess
import threading
import time
from pathlib import Path

from common.models import RipJob, naive_utcnow
from ripper_service import active_jobs

logger = logging.getLogger(__name__)

_PROGRESS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:done)?", re.IGNORECASE)
_DIRTY_ERROR_RE = re.compile(r"error reading", re.IGNORECASE)
_DIRTY_PADDING_RE = re.compile(r"padding\s+\d+\s+blocks", re.IGNORECASE)


def _is_dirty_rip_line(line: str) -> bool:
    # dvdbackup splits "Error reading" and "padding N blocks" across separate
    # lines, so treat either phrase alone as sufficient evidence.
    return bool(_DIRTY_ERROR_RE.search(line) or _DIRTY_PADDING_RE.search(line))


def detect_dirty_rip(log_text: str) -> bool:
    """
    True if dvdbackup's captured output shows it padded over a
    recoverable read error rather than failing outright (the dvdbackup
    process still exits 0 in that case). Kept isolated and
    unit-testable since the exact message format may need refinement
    against real-world dvdbackup logs.

    Used as a post-completion safety net in run_dvdbackup - the primary
    detection path checks each line live as it streams in, so this only
    ends up doing real work if a dirty line was somehow missed there
    (e.g. split across a buffered read boundary).
    """
    return bool(
        re.search(r"error reading", log_text, re.IGNORECASE)
        or re.search(r"padding\s+\d+\s+blocks", log_text, re.IGNORECASE)
    )


def _mark_dirty(disc) -> None:
    disc.rip_quality = "dirty"
    disc.needs_rerip = True


def _flag_dirty_rip_live(rip_job_id: int, line: str, session) -> bool:
    """
    Persist the dirty-rip flag the moment it's seen mid-rip, rather than
    waiting for dvdbackup to finish, so the UI can show the warning while
    the disc is still "ripping"/"building". Returns True if a disc was
    found and flagged (i.e. the caller can skip the post-completion
    fallback check).
    """
    rip_job = session.get(RipJob, rip_job_id)
    disc = rip_job.disc if rip_job else None
    if disc is None:
        return False

    _mark_dirty(disc)
    session.commit()
    logger.warning(
        "Dirty rip detected live for disc #%s - read error at %s",
        disc.id, line.strip(),
    )
    return True


_TITLE_COUNT_RE = re.compile(r"scan:\s+(\d+)\s+title\(s\)\s+found", re.IGNORECASE)
_VALID_TITLE_RE = re.compile(r"scan thread found\s+(\d+)\s+valid title\(s\)", re.IGNORECASE)
_DURATION_RE = re.compile(r"\+\s+duration:\s+(\d+):(\d+):(\d+)")
_DVD_RIP_TIMEOUT_SECONDS = 3600  # 60 minutes


def scan_for_copy_protection(device_path: str, fake_mode: bool) -> dict:
    """
    Run HandBrakeCLI --scan --main-feature to detect copy protection before
    dvdbackup. Returns {"protected": bool, "reason": str, "title_count": int}.
    Never raises. In fake_mode always returns not-protected.
    """
    if fake_mode:
        return {"protected": False, "reason": "", "title_count": 0}

    try:
        result = subprocess.run(
            ["HandBrakeCLI", "-i", device_path, "--scan"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        output = result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        logger.warning("HandBrakeCLI scan timed out for %s — skipping protection check", device_path)
        return {"protected": False, "reason": "", "title_count": 0}
    except FileNotFoundError:
        logger.debug("HandBrakeCLI not found — skipping protection scan for %s", device_path)
        return {"protected": False, "reason": "", "title_count": 0}
    except Exception as exc:
        logger.warning("HandBrakeCLI scan failed for %s: %s", device_path, exc)
        return {"protected": False, "reason": "", "title_count": 0}

    title_count = 0
    m = _TITLE_COUNT_RE.search(output)
    if m:
        title_count = int(m.group(1))

    m_valid = _VALID_TITLE_RE.search(output)
    valid_count = int(m_valid.group(1)) if m_valid else None

    if valid_count is not None and valid_count == 0:
        reason = (
            f"Disc appears copy protected (ARccOS or similar) — "
            f"{title_count} title(s) found, 0 valid"
        )
        logger.info("Copy protection detected on %s: %s", device_path, reason)
        return {"protected": True, "reason": reason, "title_count": title_count}

    if title_count > 50:
        reason = (
            f"Disc appears copy protected (ARccOS or similar) — "
            f"{title_count} title(s) found, 0 valid"
        )
        logger.info("Copy protection suspected on %s: >50 titles (%d)", device_path, title_count)
        return {"protected": True, "reason": reason, "title_count": title_count}

    m_dur = _DURATION_RE.search(output)
    if m_dur:
        hours, mins, secs = int(m_dur.group(1)), int(m_dur.group(2)), int(m_dur.group(3))
        total_minutes = hours * 60 + mins + secs / 60
        if total_minutes < 30:
            reason = (
                f"Disc appears copy protected (ARccOS or similar) — "
                f"main feature duration {total_minutes:.0f} min is suspiciously short"
            )
            logger.info("Copy protection suspected on %s: main feature only %dm", device_path, total_minutes)
            return {"protected": True, "reason": reason, "title_count": title_count}

    return {"protected": False, "reason": "", "title_count": title_count}


def run_dvdbackup(device_path, scratch_dir, disc_label, fake_mode, rip_job_id, session_factory, inject_dirty: bool = False) -> dict:
    """
    Run dvdbackup (real or fake) for one disc, updating rip_job progress
    as output streams in. Also watches each line for a dirty-rip read
    error and flags the disc as soon as one is seen, rather than waiting
    for completion (see _flag_dirty_rip_live).

    inject_dirty only has an effect when fake_mode is also True - it
    tells the fake stand-in to simulate a read error partway through, for
    testing dirty-rip detection without real hardware (see job_starter's
    fake_dirty_mode handling, which decides when this is set).

    Returns {"success": bool, "log": str, "return_code": int|None}, plus
    "dirty": bool when success is True (see detect_dirty_rip).
    Never raises - any failure is captured and reflected in the result.
    """
    if fake_mode:
        command = [
            "python3", "-m", "ripper_service.fake_tools.fake_dvdbackup",
            "-i", device_path, "-o", scratch_dir, "-n", disc_label,
        ]
        if inject_dirty:
            command.append("--dirty")
    else:
        command = [
            "dvdbackup", "-p", "-M",
            "-i", device_path, "-o", scratch_dir, "-n", disc_label,
        ]

    log_lines = []
    session = session_factory()

    try:
        # Defense in depth: main.py creates this at service startup, but a
        # long-running service could outlive an externally-cleared /tmp
        # without a restart, so confirm it again right before use.
        os.makedirs(scratch_dir, exist_ok=True)

        if active_jobs.was_rolled_back(rip_job_id):
            # Rolled back between being queued for start and actually
            # launching (tight race) - don't bother starting the real work.
            logger.info("Rip job %s was rolled back before starting - skipping launch", rip_job_id)
            return {"success": False, "log": "Rolled back before starting", "return_code": None}

        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        active_jobs.set_process(rip_job_id, proc)

        timed_out = False

        def _kill_on_timeout():
            nonlocal timed_out
            timed_out = True
            logger.warning(
                "dvdbackup timed out after 60 minutes for rip_job %s — killing process",
                rip_job_id,
            )
            try:
                proc.kill()
            except Exception:
                pass

        timeout_timer = threading.Timer(_DVD_RIP_TIMEOUT_SECONDS, _kill_on_timeout)
        timeout_timer.start()

        dirty_detected_live = False
        last_progress_write = 0.0
        progress_sample_logged = False
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                log_lines.append(line)
                if not progress_sample_logged and _PROGRESS_RE.search(line):
                    logger.info("dvdbackup progress line format (rip_job %s): %r", rip_job_id, line)
                    progress_sample_logged = True
                last_progress_write = _maybe_update_progress(line, rip_job_id, session, last_write=last_progress_write)
                if not dirty_detected_live and _is_dirty_rip_line(line):
                    dirty_detected_live = _flag_dirty_rip_live(rip_job_id, line, session)
        finally:
            timeout_timer.cancel()

        proc.wait()

        full_log = "\n".join(log_lines)
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is not None:
            rip_job.log = full_log
            session.commit()

        success = proc.returncode == 0
        result = {"success": success, "log": full_log, "return_code": proc.returncode}
        if timed_out:
            result["timed_out"] = True
        if success:
            if dirty_detected_live:
                dirty = True
            else:
                dirty = detect_dirty_rip(full_log)
                if dirty:
                    disc = rip_job.disc if rip_job else None
                    if disc is not None:
                        _mark_dirty(disc)
                        session.commit()
                        logger.warning(
                            "Dirty rip detected post-completion for disc #%s - missed "
                            "by the live per-line check, flagging now as a fallback",
                            disc.id,
                        )
            result["dirty"] = dirty
        return result

    except Exception as exc:
        logger.exception("run_dvdbackup crashed for rip_job %s", rip_job_id)
        full_log = "\n".join(log_lines) + f"\n\nException: {exc}"
        try:
            rip_job = session.get(RipJob, rip_job_id)
            if rip_job is not None:
                rip_job.log = full_log
                session.commit()
        except Exception:
            logger.exception("Failed to persist crash log for rip_job %s", rip_job_id)
        return {"success": False, "log": full_log, "return_code": None}

    finally:
        session.close()


_ISO9660_SAFE = frozenset(string.ascii_uppercase + string.digits + "_")


def sanitize_volume_label(label: str) -> str:
    """
    Sanitize a string for use as an ISO 9660 Volume ID (-V argument to mkisofs).
    ISO 9660 Level 1 restricts volume IDs to [A-Z0-9_], max 32 characters.
    Returns "DVD" if the sanitized result would be empty.
    """
    sanitized = "".join(c if c in _ISO9660_SAFE else "_" for c in label.upper())[:32]
    return sanitized or "DVD"


def read_disc_size_bytes(device_path: str) -> "int | None":
    """Return the optical disc's total byte count via blockdev, or None on failure."""
    try:
        result = subprocess.run(
            ["blockdev", "--getsize64", device_path],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            return int(result.stdout.strip())
    except Exception:
        pass
    return None


def _vts_count_from_ifo(video_ts_dir: Path) -> "int | None":
    """Read vmg_nr_of_title_sets from VIDEO_TS.IFO (big-endian uint16 at offset 0x3E)."""
    ifo = video_ts_dir / "VIDEO_TS.IFO"
    try:
        data = ifo.read_bytes()
        if len(data) >= 0x3E + 2:
            return struct.unpack_from(">H", data, 0x3E)[0]
    except OSError:
        pass
    return None


def check_iso_completeness(
    iso_path: str,
    video_ts_parent: str,
    disc_size_bytes: "int | None" = None,
) -> "tuple[bool, str]":
    """
    Check whether the ISO built from video_ts_parent looks complete.

    Two independent checks (either failure triggers the MakeMKV fallback):
    1. Size ratio: iso_size < 50% of disc_size_bytes (when disc_size_bytes is known).
    2. VTS structure: each VTS in VIDEO_TS.IFO (by vmg_nr_of_title_sets) must have
       its first title VOB (VTS_XX_1.VOB). A missing title VOB means dvdbackup
       silently omitted that title's content.

    Returns (complete: bool, reason: str). reason is non-empty when not complete.
    Never raises.
    """
    # --- Check 1: size ratio ---
    if disc_size_bytes and disc_size_bytes > 0:
        try:
            iso_size = os.path.getsize(iso_path)
            if iso_size < disc_size_bytes * 0.5:
                pct = iso_size / disc_size_bytes * 100
                return False, (
                    f"ISO ({iso_size:,} B) is only {pct:.0f}% of disc size "
                    f"({disc_size_bytes:,} B) — dvdbackup may have silently omitted content"
                )
        except OSError:
            pass

    # --- Check 2: VTS title VOBs ---
    video_ts = Path(video_ts_parent) / "VIDEO_TS"
    if not video_ts.is_dir():
        return True, ""

    vts_count = _vts_count_from_ifo(video_ts)
    if not vts_count:
        return True, ""  # can't determine VTS count; skip structural check

    missing = []
    for vts_num in range(1, vts_count + 1):
        title_vob = video_ts / f"VTS_{vts_num:02d}_1.VOB"
        if not title_vob.exists():
            missing.append(f"VTS_{vts_num:02d}")

    if missing:
        return False, (
            f"Title VOBs missing for {', '.join(missing)} "
            f"(VIDEO_TS.IFO lists {vts_count} title set(s)) — "
            f"dvdbackup silently omitted title content (incomplete ISO)"
        )

    return True, ""


def run_mkisofs(scratch_subdir, output_iso_path, volume_label, fake_mode, rip_job_id, session_factory) -> dict:
    """
    Build an ISO from scratch_subdir (the directory dvdbackup wrote
    VIDEO_TS/AUDIO_TS into - real or fake), updating rip_job progress as
    output streams in.

    volume_label is embedded as the ISO 9660 Volume ID via -V; it is
    sanitized to [A-Z0-9_] and truncated to 32 chars automatically.

    Returns {"success": bool, "log": str, "return_code": int|None}.
    Never raises - any failure is captured and reflected in the result.
    """
    if fake_mode:
        command = [
            "python3", "-m", "ripper_service.fake_tools.fake_mkisofs",
            "-o", output_iso_path, scratch_subdir,
        ]
    else:
        command = [
            "mkisofs", "-dvd-video",
            "-V", sanitize_volume_label(volume_label),
            "-o", output_iso_path, scratch_subdir,
        ]

    log_lines = []
    session = session_factory()

    try:
        # dvd_store/raw/<disc_id>/ won't exist yet for a new disc.
        os.makedirs(os.path.dirname(output_iso_path), exist_ok=True)

        if active_jobs.was_rolled_back(rip_job_id):
            logger.info("Rip job %s was rolled back before mkisofs started - skipping launch", rip_job_id)
            return {"success": False, "log": "Rolled back before starting", "return_code": None}

        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        active_jobs.set_process(rip_job_id, proc)

        last_progress_write = 0.0
        for line in proc.stdout:
            line = line.rstrip("\n")
            log_lines.append(line)
            last_progress_write = _maybe_update_progress(
                line, rip_job_id, session, stage_override="Building ISO", last_write=last_progress_write,
            )

        proc.wait()

        full_log = "\n".join(log_lines)
        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is not None:
            # Append rather than overwrite, so the dvdbackup log from the
            # earlier sub-step is preserved alongside this one.
            rip_job.log = (rip_job.log + "\n\n--- mkisofs ---\n" if rip_job.log else "") + full_log
            session.commit()

        return {"success": proc.returncode == 0, "log": full_log, "return_code": proc.returncode}

    except Exception as exc:
        logger.exception("run_mkisofs crashed for rip_job %s", rip_job_id)
        full_log = "\n".join(log_lines) + f"\n\nException: {exc}"
        try:
            rip_job = session.get(RipJob, rip_job_id)
            if rip_job is not None:
                rip_job.log = (rip_job.log + "\n\n--- mkisofs ---\n" if rip_job.log else "") + full_log
                session.commit()
        except Exception:
            logger.exception("Failed to persist crash log for rip_job %s", rip_job_id)
        return {"success": False, "log": full_log, "return_code": None}

    finally:
        session.close()


_PROGRESS_THROTTLE_SECONDS = 3.0


def _maybe_update_progress(line: str, rip_job_id: int, session, stage_override: str | None = None, last_write: float = 0.0) -> float:
    match = _PROGRESS_RE.search(line)
    if not match:
        return last_write

    now = time.time()
    if now - last_write < _PROGRESS_THROTTLE_SECONDS:
        return last_write

    percent = int(float(match.group(1)))
    if stage_override is not None:
        stage = stage_override
    else:
        stage = line.split(":", 1)[0].strip() if ":" in line else line.strip()

    rip_job = session.get(RipJob, rip_job_id)
    if rip_job is None:
        return last_write

    rip_job.progress_percent = percent
    rip_job.progress_stage = stage
    rip_job.progress_updated_at = naive_utcnow()
    session.commit()
    return now


# ---------------------------------------------------------------------------
# CD (cdparanoia) - one call per track, no separate build step.
# ---------------------------------------------------------------------------

# cdparanoia (without -e) stderr formats:
#   Header:   "Ripping from sector   32025 (track  3 [0:00.00])"
#             "          to sector   50599 (track  3 [4:07.49])"
#   Progress: " (== PROGRESS == [    >                    | 037910 00 ] == :-) O ==)"
#             group 1 = current sector number after the pipe
_CD_PROGRESS_RE = re.compile(r'\(== PROGRESS ==.*\|\s*(\d+)\s')
_FROM_SECTOR_RE = re.compile(r'Ripping from sector\s+(\d+)')
_TO_SECTOR_RE = re.compile(r'to sector\s+(\d+)')

# Dirty-track detection without -e: cdparanoia prints error text to stderr
# when it can't read a sector. Patterns are best-effort and need real-world
# verification against a scratched disc.
_CD_DIRTY_RE = re.compile(r'(read error|jitter|skip|can.t read|uncorrectable)', re.IGNORECASE)

# 16-bit stereo PCM at 44.1kHz - used only to size the --total-bytes arg
# passed to the fake cdparanoia stand-in.
_CD_BYTES_PER_SECOND = 176400


def _is_dirty_track_line(line: str) -> bool:
    return bool(_CD_DIRTY_RE.search(line))


def detect_dirty_track(log_text: str) -> bool:
    """
    Best-effort scan of cdparanoia stderr for read-error indicators.
    Patterns may need refinement against real scratched-disc output.
    """
    return any(_is_dirty_track_line(line) for line in log_text.splitlines())


def run_cdparanoia(
    device_path, track_number, output_wav_path, duration_seconds, stage_label,
    fake_mode, rip_job_id, session_factory, inject_dirty: bool = False,
    track_timeout_seconds: int = 600,
) -> dict:
    """
    Rip one CD track (real cdparanoia or its fake_rip_mode stand-in),
    updating rip_job progress as output streams in. No build step for
    CD - this writes the final WAV directly.

    Progress is derived from the sector range in cdparanoia's header lines
    ("Ripping from sector X ... to sector Y") and the byte offset in each
    "##: N [op] @ BYTE" progress line; percent = (byte - start_byte) /
    total_bytes * 100 where start/total come from start_sector * 2352.
    duration_seconds is passed to the fake stand-in only (so it knows how
    long to simulate); it is not used for progress on real hardware.

    inject_dirty only has an effect when fake_mode is also True - see
    job_starter's fake_dirty_mode handling, which decides when this is
    set (mirrors run_dvdbackup's inject_dirty).

    Returns {"success": bool, "log": str, "return_code": int|None}, plus
    "dirty": bool when success is True (see detect_dirty_track).
    Never raises - any failure is captured and reflected in the result.
    """
    if fake_mode:
        total_bytes = duration_seconds * _CD_BYTES_PER_SECOND if duration_seconds else 0
        command = [
            "python3", "-m", "ripper_service.fake_tools.fake_cdparanoia",
            "-d", device_path, "-t", str(track_number), "-o", output_wav_path,
            "--total-bytes", str(int(total_bytes)),
        ]
        if inject_dirty:
            command.append("--dirty")
    else:
        command = ["cdparanoia", "-d", device_path, "-w", str(track_number), output_wav_path]

    log_lines = []
    session = session_factory()

    try:
        # dest dir won't exist yet for a new disc.
        os.makedirs(os.path.dirname(output_wav_path), exist_ok=True)

        if active_jobs.was_rolled_back(rip_job_id):
            logger.info(
                "Rip job %s was rolled back before track %s started - skipping launch",
                rip_job_id, track_number,
            )
            return {"success": False, "log": "Rolled back before starting", "return_code": None}

        # Sector range from cdparanoia's header lines; populated before the
        # first PROGRESS line appears. last_written_percent starts at -1 so
        # the first real update (0% or higher) always writes to the DB.
        start_sector = None
        end_sector = None
        track_start_time = time.time()
        progress_samples = []   # (elapsed_seconds, percent) captured at each DB write
        last_written_percent = -1

        def _handle_line(line: str) -> None:
            nonlocal start_sector, end_sector, last_written_percent
            log_lines.append(line)

            m = _FROM_SECTOR_RE.search(line)
            if m:
                start_sector = int(m.group(1))
                return

            m = _TO_SECTOR_RE.search(line)
            if m:
                end_sector = int(m.group(1))
                if start_sector is not None:
                    logger.info(
                        "Track %s sector range: %s to %s (%s sectors)",
                        track_number, start_sector, end_sector, end_sector - start_sector,
                    )
                return

            m = _CD_PROGRESS_RE.search(line)
            if m and start_sector is not None and end_sector is not None and end_sector > start_sector:
                current_sector = int(m.group(1))
                percent = max(0, min(99, int(
                    (current_sector - start_sector) / (end_sector - start_sector) * 100
                )))
                logger.debug(
                    "PROGRESS sector=%d pct=%d last_pct=%d write=%s",
                    current_sector, percent, last_written_percent,
                    percent != last_written_percent,
                )
                if percent != last_written_percent:
                    rip_job = session.get(RipJob, rip_job_id)
                    if rip_job is not None:
                        rip_job.progress_percent = percent
                        rip_job.progress_stage = stage_label
                        rip_job.progress_updated_at = naive_utcnow()
                        session.commit()
                    last_written_percent = percent
                    progress_samples.append((time.time() - track_start_time, percent))

        proc = None
        timed_out = False

        def _kill_on_timeout():
            nonlocal timed_out
            timed_out = True
            logger.warning(
                "cdparanoia timed out after %ds for track %s (rip_job %s) — killing process",
                track_timeout_seconds, track_number, rip_job_id,
            )
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass

        timeout_timer = threading.Timer(track_timeout_seconds, _kill_on_timeout)

        if fake_mode:
            # fake_cdparanoia is a Python script we control; PIPE works fine.
            proc = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            active_jobs.set_process(rip_job_id, proc)
            timeout_timer.start()
            try:
                for line in proc.stderr:
                    line = line.rstrip('\r\n')
                    if line:
                        _handle_line(line)
            finally:
                timeout_timer.cancel()

            proc.wait()
        else:
            # Real cdparanoia suppresses PROGRESS lines when stderr is not a
            # terminal. Use a pty so it believes it's writing to one.
            master_fd, slave_fd = pty.openpty()
            proc = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=slave_fd,
                close_fds=True,
            )
            os.close(slave_fd)
            active_jobs.set_process(rip_job_id, proc)
            timeout_timer.start()

            try:
                buf = ""
                while True:
                    r, _, _ = select.select([master_fd], [], [], 0.1)
                    if r:
                        try:
                            data = os.read(master_fd, 4096).decode("utf-8", errors="replace")
                            buf += data
                            while "\r" in buf or "\n" in buf:
                                for sep in ("\r\n", "\r", "\n"):
                                    if sep in buf:
                                        line, buf = buf.split(sep, 1)
                                        if line.strip():
                                            _handle_line(line.strip())
                                        break
                        except OSError:
                            break
                    if proc.poll() is not None:
                        try:
                            while True:
                                r, _, _ = select.select([master_fd], [], [], 0.05)
                                if not r:
                                    break
                                data = os.read(master_fd, 4096).decode("utf-8", errors="replace")
                                buf += data
                        except OSError:
                            pass
                        break

                if buf.strip():
                    _handle_line(buf.strip())

                try:
                    os.close(master_fd)
                except OSError:
                    pass
            finally:
                timeout_timer.cancel()

            proc.wait()

        returncode = proc.returncode

        if timed_out:
            log_lines.append(
                f"[timeout] cdparanoia killed after {track_timeout_seconds}s — track {track_number} timed out"
            )

        full_log = "\n".join(log_lines)
        if progress_samples:
            sample_str = ", ".join(f"{p}%@{t:.0f}s" for t, p in progress_samples)
            full_log += f"\n--- Progress samples: {sample_str}"

        rip_job = session.get(RipJob, rip_job_id)
        if rip_job is not None:
            rip_job.log = (rip_job.log + f"\n\n--- {stage_label} ---\n" if rip_job.log else "") + full_log
            if returncode == 0:
                rip_job.progress_percent = 100
                rip_job.progress_stage = stage_label
                rip_job.progress_updated_at = naive_utcnow()
            session.commit()

        success = returncode == 0
        result = {"success": success, "log": full_log, "return_code": returncode}
        if success:
            if not os.path.exists(output_wav_path) or os.path.getsize(output_wav_path) == 0:
                msg = (
                    f"WAV file missing or empty after rip — datastore may not be mounted "
                    f"(expected: {output_wav_path})"
                )
                logger.error("Track %s rip_job %s: %s", track_number, rip_job_id, msg)
                return {"success": False, "log": full_log + f"\n{msg}", "return_code": returncode}
            result["dirty"] = detect_dirty_track(full_log)
        return result

    except Exception as exc:
        logger.exception("run_cdparanoia crashed for rip_job %s track %s", rip_job_id, track_number)
        full_log = "\n".join(log_lines) + f"\n\nException: {exc}"
        try:
            rip_job = session.get(RipJob, rip_job_id)
            if rip_job is not None:
                rip_job.log = (rip_job.log + f"\n\n--- {stage_label} ---\n" if rip_job.log else "") + full_log
                session.commit()
        except Exception:
            logger.exception("Failed to persist crash log for rip_job %s track %s", rip_job_id, track_number)
        return {"success": False, "log": full_log, "return_code": None}

    finally:
        session.close()
