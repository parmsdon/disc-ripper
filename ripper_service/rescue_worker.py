"""
Rescue action worker (both prod and dev).

process_rescue_runs(session, cfg, session_factory) is called from the main
poll loop.  It handles:
1. Startup cleanup: marks any rescue_runs left 'running' as 'interrupted'
   (ddrescue can resume from its mapfile).
2. Cancel requests: signals the active run's subprocess.
3. Starting the next pending run in a background thread.

Log handling:
- Full raw stdout+stderr written to <rescue_dir>/<disc_id>-<fp>/run_<id>.log
- DB column rescue_runs.log holds the VT100-rendered tail (ESC[nA and \\r applied)
- UI fetches GET /api/rescue/log?run_id=N; server always returns the full rendered log
"""

import logging
import os
import re
import select
import shutil
import signal
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import func as sa_func, select as sa_select
from sqlalchemy.exc import OperationalError

from common.config import get_store_path
from common.encode_invalidation import invalidate_encode_jobs_for_rerip
from common.encode_queue import create_encode_jobs
from common.models import (
    Catalog, Disc, DiscStatus, Drive, DiscType, JobStatus,
    RescueFile, RescueRun, RipJob, Setting, naive_utcnow,
)
from ripper_service.disc_id import compute_dvd_id
from ripper_service.log_writer import write_log_event
from ripper_service.makemkv_worker import find_disc_index
from ripper_service.rip_worker import check_iso_completeness

logger = logging.getLogger(__name__)

LOG_TAIL_BYTES = 50_000

_startup_done = False
_last_reconcile_at: "datetime | None" = None
_RECONCILE_INTERVAL_SECONDS = 3600
_active_lock = threading.Lock()
# {run_id: {"thread": Thread, "proc": Popen|None, "cancelled": Event}}
_active: dict = {}

# Conservative fallback: first 1 MiB must be fully rescued before trusting
# isoinfo.  Used only when the PVD cannot be parsed from the image stub.
_ISOINFO_SAFE_BYTES = 1 * 1024 * 1024

# Per-run timestamp of the last isoinfo attempt (monotonic seconds).
# Limits retries to once per _VTS_RETRY_INTERVAL while filesystem area is
# still being written, so the main update loop is not spammed with isoinfo
# calls that will fail.
_vts_extents_last_attempt: dict[int, float] = {}
_VTS_RETRY_INTERVAL = 30.0


def _folder_sizes(folder_path: Path, disc_id: "int | None") -> "tuple[int | None, int | None]":
    """Return (image_bytes, total_bytes) for a rescue work folder."""
    try:
        total = sum(f.stat().st_size for f in folder_path.rglob("*") if f.is_file())
    except OSError:
        return None, None
    img_bytes = None
    if disc_id is not None:
        img_path = folder_path / f"{disc_id}.img"
        try:
            if img_path.exists():
                img_bytes = img_path.stat().st_size
        except OSError:
            pass
    return img_bytes, total


def _upsert_rescue_file(disc_id: int, env: str, folder_name: str, rescue_dir: str, session_factory) -> None:
    """Create or update the RescueFile row for disc_id with current disk sizes."""
    folder_path = Path(rescue_dir) / folder_name
    img_bytes, total_bytes = _folder_sizes(folder_path, disc_id)
    for _ in range(3):
        sess = session_factory()
        try:
            rf = sess.scalars(sa_select(RescueFile).where(RescueFile.disc_id == disc_id)).first()
            if rf is None:
                rf = RescueFile(disc_id=disc_id, env=env, folder=folder_name)
                sess.add(rf)
            rf.image_bytes = img_bytes
            rf.total_bytes = total_bytes
            rf.updated_at = naive_utcnow()
            sess.commit()
            return
        except Exception:
            logger.warning("_upsert_rescue_file disc %s: retrying", disc_id, exc_info=True)
            try:
                sess.rollback()
            except Exception:
                pass
        finally:
            sess.close()


def _remove_rescue_file(session_factory, *, disc_id: "int | None" = None, folder: "str | None" = None) -> None:
    """Delete the RescueFile row by disc_id or by folder name."""
    sess = session_factory()
    try:
        if disc_id is not None:
            rf = sess.scalars(sa_select(RescueFile).where(RescueFile.disc_id == disc_id)).first()
        elif folder is not None:
            rf = sess.scalars(sa_select(RescueFile).where(RescueFile.folder == folder)).first()
        else:
            return
        if rf:
            sess.delete(rf)
            sess.commit()
    except Exception:
        logger.warning("_remove_rescue_file failed", exc_info=True)
        try:
            sess.rollback()
        except Exception:
            pass
    finally:
        sess.close()


def reconcile_rescue_files(rescue_dir: str, env: str, session_factory) -> None:
    """Scan rescue_dir and sync rescue_files table with actual disk state.

    Removes rows for missing folders, adds orphan rows for untracked folders,
    and updates sizes for all entries.
    """
    rescue_path = Path(rescue_dir)
    if not rescue_path.is_dir():
        logger.warning("reconcile_rescue_files: rescue_dir %s not accessible", rescue_dir)
        return

    try:
        actual_dirs = {d.name: d for d in rescue_path.iterdir() if d.is_dir()}
    except OSError as exc:
        logger.warning("reconcile_rescue_files: cannot list %s: %s", rescue_dir, exc)
        return

    sess = session_factory()
    try:
        existing_rows = sess.scalars(sa_select(RescueFile).where(RescueFile.env == env)).all()

        # Remove rows for folders that no longer exist on disk
        for row in existing_rows:
            if row.folder not in actual_dirs:
                logger.info("reconcile_rescue_files: removing stale row for folder %s", row.folder)
                sess.delete(row)
        sess.flush()

        # Upsert rows for all actual folders
        db_by_folder = {row.folder: row for row in existing_rows if row.folder in actual_dirs}

        for folder_name, folder_path in actual_dirs.items():
            # Try to extract disc_id from folder name "{disc_id}-{fp}"
            disc_id = None
            parts = folder_name.split("-", 1)
            if parts[0].isdigit():
                candidate_id = int(parts[0])
                if sess.get(Disc, candidate_id) is not None:
                    disc_id = candidate_id

            img_bytes, total_bytes = _folder_sizes(folder_path, disc_id)

            rf = db_by_folder.get(folder_name)
            if rf is None:
                rf = RescueFile(env=env, folder=folder_name)
                sess.add(rf)
            rf.disc_id = disc_id
            rf.image_bytes = img_bytes
            rf.total_bytes = total_bytes
            rf.updated_at = naive_utcnow()

        sess.commit()
        logger.info(
            "reconcile_rescue_files: %d folder(s), %d existing DB row(s)",
            len(actual_dirs), len(existing_rows),
        )
    except Exception:
        logger.warning("reconcile_rescue_files failed", exc_info=True)
        try:
            sess.rollback()
        except Exception:
            pass
    finally:
        sess.close()


def _update_rescue_settings(session, cfg: dict) -> None:
    """Write ripper-side rescue state to Settings so the API can read it.

    Called each poll; updates three keys:
      ripper_rescue_dir    — actual path if configured and exists, else ""
      ripper_rescue_free_gb — free disk space as a decimal string, else ""
      ripper_rescue_img    — abs path to ddrescue .img for the current disc, else ""
    """
    env = cfg.get("environment", "dev")
    rescue_dir = cfg.get("storage", {}).get("rescue_dir") or ""

    fs_total_value = ""
    fs_free_value = ""
    if rescue_dir and os.path.isdir(rescue_dir):
        dir_value = rescue_dir
        try:
            st = os.statvfs(rescue_dir)
            free_value = str(round(st.f_bavail * st.f_frsize / 1e9, 1))
            fs_total_value = str(st.f_blocks * st.f_frsize)
            fs_free_value = str(st.f_bavail * st.f_frsize)
        except Exception:
            free_value = ""
    else:
        dir_value = ""
        free_value = ""

    img_value = ""
    img_bytes_value = ""
    if dir_value:
        # Check ALL active drives, not just the first one: the eligible disc may
        # be in Drive 2, Drive 3, etc.  The first drive whose disc has a matching
        # .img file wins; ties are broken by ascending drive id.
        all_drives = session.scalars(
            sa_select(Drive)
            .where(Drive.env == env, Drive.active.is_(True))
            .order_by(Drive.id)
        ).all()
        for drive in all_drives:
            disc = session.scalars(
                sa_select(Disc)
                .where(
                    Disc.drive_id == drive.id,
                    Disc.status.in_([
                        DiscStatus.queued, DiscStatus.ripping,
                        DiscStatus.ripped, DiscStatus.error,
                        DiscStatus.cancelled,
                    ])
                )
                .order_by(Disc.created_at.desc())
                .limit(1)
            ).first()
            if disc and disc.disc_fingerprint:
                safe_fp = disc.disc_fingerprint.replace(":", "-")
                img_path = Path(dir_value) / f"{disc.id}-{safe_fp}" / f"{disc.id}.img"
                if img_path.exists():
                    img_value = str(img_path)
                    try:
                        img_bytes_value = str(img_path.stat().st_size)
                    except OSError:
                        img_bytes_value = ""
                    break  # found the image; stop scanning drives

    # Aggregate rescue folder sizes from the rescue_files table.
    files_bytes_value = "0"
    files_disc_count_value = "0"
    try:
        row = session.execute(
            sa_select(
                sa_func.coalesce(sa_func.sum(RescueFile.total_bytes), 0),
                sa_func.count(sa_func.distinct(RescueFile.disc_id)),
            ).where(RescueFile.env == env)
        ).one()
        files_bytes_value = str(int(row[0]))
        files_disc_count_value = str(int(row[1]))
    except Exception:
        pass

    for key, value in [
        ("ripper_rescue_dir", dir_value),
        ("ripper_rescue_free_gb", free_value),
        ("ripper_rescue_fs_total_bytes", fs_total_value),
        ("ripper_rescue_fs_free_bytes", fs_free_value),
        ("ripper_rescue_files_bytes", files_bytes_value),
        ("ripper_rescue_files_disc_count", files_disc_count_value),
        ("ripper_rescue_img", img_value),
        ("ripper_rescue_img_bytes", img_bytes_value),
    ]:
        setting = session.get(Setting, key)
        if setting:
            if setting.value != value:
                setting.value = value
        else:
            session.add(Setting(key=key, value=value))
    session.commit()


def process_rescue_runs(session, cfg: dict, session_factory) -> None:
    global _startup_done, _last_reconcile_at

    rescue_dir = cfg.get("storage", {}).get("rescue_dir")
    env = cfg.get("environment", "dev")

    if not _startup_done:
        _do_startup_cleanup(session, session_factory, rescue_dir=rescue_dir)
        _startup_done = True
        if rescue_dir:
            reconcile_rescue_files(rescue_dir, env, session_factory)
            _last_reconcile_at = naive_utcnow()

    _update_rescue_settings(session, cfg)

    # Hourly reconcile
    if rescue_dir:
        now = naive_utcnow()
        if _last_reconcile_at is None or (now - _last_reconcile_at).total_seconds() >= _RECONCILE_INTERVAL_SECONDS:
            _last_reconcile_at = now
            reconcile_rescue_files(rescue_dir, env, session_factory)

    # Handle cancel requests for the running action.
    with _active_lock:
        active_run_ids = list(_active.keys())

    for run_id in active_run_ids:
        run = session.get(RescueRun, run_id)
        if run and run.cancel_requested:
            with _active_lock:
                info = _active.get(run_id)
            if info and not info["cancelled"].is_set():
                info["cancelled"].set()
                proc = info.get("proc")
                if proc and proc.poll() is None:
                    logger.info("Rescue run %s: sending SIGTERM (cancel requested)", run_id)
                    proc.terminate()

    # Clean up dead threads.
    with _active_lock:
        dead = [rid for rid, info in _active.items() if not info["thread"].is_alive()]
        for rid in dead:
            del _active[rid]

    # Start next pending run only if nothing is currently active.
    with _active_lock:
        already_running = bool(_active)
    if already_running:
        return

    env = cfg.get("environment", "dev")
    pending = session.scalars(
        sa_select(RescueRun)
        .where(RescueRun.status == "pending", RescueRun.env == env)
        .order_by(RescueRun.created_at)
        .limit(1)
    ).first()
    if pending is None:
        return

    pending.status = "running"
    pending.started_at = naive_utcnow()
    session.commit()

    cancelled_event = threading.Event()
    t = threading.Thread(
        target=_run_action,
        args=(pending.id, cfg, session_factory, cancelled_event),
        daemon=True,
    )
    with _active_lock:
        _active[pending.id] = {"thread": t, "proc": None, "cancelled": cancelled_event}

    t.start()
    logger.info("Rescue run %s started (action=%s)", pending.id, pending.action)


def _do_startup_cleanup(session, session_factory, rescue_dir=None) -> None:
    stuck = session.scalars(
        sa_select(RescueRun).where(RescueRun.status == "running")
    ).all()
    for run in stuck:
        run.status = "interrupted"
        logger.warning("Rescue run %s marked interrupted (was running at startup)", run.id)
    if stuck:
        session.commit()
        # Refresh DB log for each interrupted run so their final lines are visible.
        if rescue_dir:
            for run in stuck:
                try:
                    disc = session.get(Disc, run.disc_id) if run.disc_id else None
                    if not disc:
                        continue
                    safe_fp = (disc.disc_fingerprint or "unknown").replace(":", "-")
                    log_path = Path(rescue_dir) / f"{disc.id}-{safe_fp}" / f"run_{run.id}.log"
                    if log_path.exists():
                        _refresh_db_log(run.id, log_path, session_factory)
                except Exception:
                    logger.warning("Could not refresh log for interrupted run %s", run.id, exc_info=True)


def _update_active_proc(run_id: int, proc) -> None:
    with _active_lock:
        if run_id in _active:
            _active[run_id]["proc"] = proc


def _terminate_proc(proc) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            proc.wait()


def _process_cr(text: str) -> str:
    """Collapse carriage-return progress redraws into clean lines."""
    result = []
    current = []
    for ch in text:
        if ch == '\r':
            current.clear()
        elif ch == '\n':
            result.append(''.join(current))
            current.clear()
        else:
            current.append(ch)
    if current:
        result.append(''.join(current))
    return '\n'.join(result)


def _apply_vt100(text: str) -> str:
    """Apply ESC[nA cursor-up and \\r terminal emulation; return rendered text.

    Processes the last raw chunk of a ddrescue log file and returns clean
    plain-text suitable for direct display.  ddrescue uses ESC[A×6 to
    overwrite the previous 6-line status block in place; this collapses
    those updates so the UI sees a single current status block rather than
    hundreds of repeated copies.
    """
    lines: list[str] = []
    cursor_line = 0
    cursor_col = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == '\r':
            cursor_col = 0
            i += 1
            continue
        if ch == '\n':
            cursor_line += 1
            cursor_col = 0
            if cursor_line >= len(lines):
                lines.append('')
            i += 1
            continue
        if ch == '\x1b':
            i += 1
            if i < len(text) and text[i] == '[':
                i += 1
                num_str = ''
                while i < len(text) and (text[i].isdigit() or text[i] == ';'):
                    num_str += text[i]
                    i += 1
                cmd = text[i] if i < len(text) else ''
                if i < len(text):
                    i += 1
                if cmd == 'A':
                    n = int(num_str) if num_str else 1
                    cursor_line = max(0, cursor_line - n)
                # All other CSI sequences (colour, erase, etc.) are silently consumed.
            elif i < len(text):
                i += 1  # consume the byte after a bare ESC
            continue
        while len(lines) <= cursor_line:
            lines.append('')
        line = lines[cursor_line]
        if cursor_col >= len(line):
            lines[cursor_line] = line + ' ' * (cursor_col - len(line)) + ch
        else:
            lines[cursor_line] = line[:cursor_col] + ch + line[cursor_col + 1:]
        cursor_col += 1
        i += 1
    # Drop trailing blank lines (arise from final \\n in the log).
    while lines and not lines[-1].strip():
        lines.pop()
    return '\n'.join(lines)


def _update_output_bytes(run_id: int, path: Path, session_factory) -> None:
    """Write current file size of path to rescue_runs.output_bytes."""
    try:
        size = path.stat().st_size if path.exists() else None
    except OSError:
        return
    if size is None:
        return
    session = session_factory()
    try:
        run = session.get(RescueRun, run_id)
        if run:
            run.output_bytes = size
            session.commit()
    except Exception:
        logger.warning("Failed to update output_bytes for rescue run %s", run_id, exc_info=True)
    finally:
        session.close()


def _parse_mapfile(map_path: Path) -> "dict | None":
    """Parse a ddrescue mapfile and return progress totals, or None on error.

    Returns dict with total_bytes, rescued_bytes, bad_bytes, untried_bytes,
    phase (pass number as string).
    Status values: '+' = rescued, '-' = bad, '?' = non-tried (untried),
    '/' = non-trimmed, '*' = non-scraped.  All non-'+'/'-' statuses count
    as untried for the "bytes still to try" display.

    The mapfile status line format is: <pos> <status_char> <pass_num>
    where status_char is one of: ? * / - + (current operation).
    """
    try:
        with open(map_path, "r", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return None

    total_bytes = 0
    rescued_bytes = 0
    bad_bytes = 0
    untried_bytes = 0
    phase = None
    status_char = None
    status_line_seen = False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 3:
            continue
        if not status_line_seen:
            status_line_seen = True
            try:
                phase = str(int(parts[2]))
            except (ValueError, IndexError):
                pass
            # parts[1] is the current operation status character — accept any
            # single char so unexpected ddrescue versions still populate the field.
            if len(parts[1]) == 1:
                status_char = parts[1]
            continue
        try:
            size = int(parts[1], 16)
            status = parts[2]
            total_bytes += size
            if status == "+":
                rescued_bytes += size
            elif status == "-":
                bad_bytes += size
            else:
                untried_bytes += size  # ?, /, * — still to be tried
        except (ValueError, IndexError):
            continue

    if not status_line_seen:
        return None

    return {
        "total_bytes": total_bytes,
        "rescued_bytes": rescued_bytes,
        "bad_bytes": bad_bytes,
        "untried_bytes": untried_bytes,
        "phase": phase,
        "status_char": status_char,
    }


def _update_mapfile_progress(run_id: int, map_path: Path, session_factory) -> None:
    """Write ddrescue mapfile progress columns to rescue_runs."""
    info = _parse_mapfile(map_path)
    if info is None:
        return
    session = session_factory()
    try:
        run = session.get(RescueRun, run_id)
        if run:
            now = naive_utcnow()
            prev_rescued = run.mapfile_rescued_bytes or 0
            run.mapfile_total_bytes = info["total_bytes"]
            run.mapfile_rescued_bytes = info["rescued_bytes"]
            run.mapfile_bad_bytes = info["bad_bytes"]
            run.mapfile_untried_bytes = info["untried_bytes"]
            run.mapfile_phase = info["phase"]
            run.mapfile_status_char = info["status_char"]
            run.mapfile_updated_at = now
            # Track when rescued bytes last increased for stall detection.
            if info["rescued_bytes"] > prev_rescued or run.mapfile_rescued_at is None:
                run.mapfile_rescued_at = now
            session.commit()
    except Exception:
        logger.warning("Failed to update mapfile progress for rescue run %s", run_id, exc_info=True)
    finally:
        session.close()


def _refresh_db_log(run_id: int, log_path: Path, session_factory) -> None:
    """Update the DB log from the current log file.

    Applies _apply_vt100 to the last LOG_TAIL_BYTES of the raw log so the
    DB stores clean rendered text.  ddrescue uses ESC[A×6 to overwrite its
    6-line status block in place; rendering server-side collapses those
    updates to a single current state rather than thousands of repeated lines.
    log_total_bytes keeps the original raw-file size for diagnostics.
    """
    if not log_path.exists():
        return
    session = session_factory()
    try:
        with open(log_path, "rb") as f:
            raw = f.read()
        raw_text = raw.decode("utf-8", errors="replace")
        total_chars = len(raw_text)
        if total_chars > LOG_TAIL_BYTES:
            tail = raw_text[-LOG_TAIL_BYTES:]
            # Trim partial first line so the visible window starts at a line boundary.
            first_nl = tail.find('\n')
            if first_nl >= 0:
                tail = tail[first_nl + 1:]
        else:
            tail = raw_text
        rendered = _apply_vt100(tail)
        run = session.get(RescueRun, run_id)
        if run:
            run.log = rendered
            run.log_total_bytes = total_chars
            session.commit()
    except Exception:
        logger.warning("Failed to refresh DB log for rescue run %s", run_id, exc_info=True)
    finally:
        session.close()


def _stream_subprocess(run_id: int, cmd: list, log_file, session_factory,
                       cancelled: threading.Event, cwd=None, output_bytes_path=None,
                       map_path=None, vts_img_path=None,
                       periodic_fn=None, periodic_interval=10.0):
    """
    Run cmd, stream output to log_file, update DB tail every ~2s.
    If output_bytes_path is set, also update rescue_runs.output_bytes with the
    current file size every poll cycle (no tool-output parsing needed).
    If map_path is set, also parse the ddrescue mapfile and write progress columns.
    If vts_img_path is set alongside map_path, also update live main_title_unreadable_bytes
    by intersecting the current mapfile with cached VTS extents (from isoinfo).
    If periodic_fn is set, it is called every periodic_interval seconds; it should
    return a string line to inject into the log (or None to inject nothing).
    Returns (returncode, was_cancelled).
    """
    import subprocess
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        cwd=cwd,
    )
    _update_active_proc(run_id, proc)
    last_db_update = time.time()
    last_periodic = time.time()

    try:
        while proc.poll() is None:
            if cancelled.is_set():
                _terminate_proc(proc)
                break
            rlist, _, _ = select.select([proc.stdout], [], [], 0.5)
            if rlist:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if chunk:
                    log_file.write(chunk)
                    log_file.flush()
            now = time.time()
            if periodic_fn and now - last_periodic >= periodic_interval:
                line = periodic_fn()
                if line:
                    log_file.write((line + "\n").encode("utf-8", errors="replace"))
                    log_file.flush()
                last_periodic = now
            if now - last_db_update > 2.0:
                _refresh_db_log(run_id, Path(log_file.name), session_factory)
                if output_bytes_path is not None:
                    _update_output_bytes(run_id, output_bytes_path, session_factory)
                if map_path is not None:
                    _update_mapfile_progress(run_id, map_path, session_factory)
                if map_path is not None and vts_img_path is not None:
                    _update_live_main_title(run_id, map_path, vts_img_path, session_factory)
                last_db_update = now
        # Drain remaining output.
        remaining = proc.stdout.read()
        if remaining:
            log_file.write(remaining)
            log_file.flush()
        proc.wait()
    finally:
        _update_active_proc(run_id, None)
        _refresh_db_log(run_id, Path(log_file.name), session_factory)
        if output_bytes_path is not None:
            _update_output_bytes(run_id, output_bytes_path, session_factory)
        if map_path is not None:
            _update_mapfile_progress(run_id, map_path, session_factory)

    was_cancelled = cancelled.is_set()
    return proc.returncode if not was_cancelled else -1, was_cancelled


def _write_log_line(log_file, msg: str) -> None:
    log_file.write((msg + "\n").encode("utf-8", errors="replace"))
    log_file.flush()


def _write_final_status(
    run_id: int,
    session_factory,
    final_status: str,
    iso_path_result,
    fp_mismatch: bool,
    log_path: "Path | None" = None,
) -> None:
    """Write the final run status to the DB, retrying on OperationalError.

    Uses a fresh short-lived session each attempt so a dropped connection
    (e.g. Postgres restart mid-run) is recovered transparently.
    """
    delay = 1.0
    for attempt in range(1, 6):
        try:
            session = session_factory()
            try:
                run = session.get(RescueRun, run_id)
                if run:
                    run.status = final_status
                    run.completed_at = naive_utcnow()
                    if iso_path_result and final_status == "done":
                        run.iso_path = str(iso_path_result)
                    if fp_mismatch:
                        run.fingerprint_mismatch = True
                    session.commit()
                return
            finally:
                session.close()
        except OperationalError:
            if attempt == 5:
                logger.error(
                    "Rescue run %s: gave up writing final status after 5 attempts",
                    run_id, exc_info=True,
                )
                return
            logger.warning(
                "Rescue run %s: OperationalError on final status write "
                "(attempt %d/5), retrying in %.1fs",
                run_id, attempt, delay,
            )
            time.sleep(delay)
            delay = min(delay * 2, 15.0)


def _run_action(run_id: int, cfg: dict, session_factory, cancelled: threading.Event) -> None:
    """
    Entry point for a rescue action running in a background thread.

    Every failure path — pre-launch validation, folder creation, action
    exceptions, unexpected crashes — records its error in the run log and
    the UI output pane.  Nothing fails silently.

    DB session strategy: the initial disc/run data is read in a short-lived
    session that is closed immediately.  All subsequent DB writes (log tails,
    output_bytes, final status) each open and close their own session so that
    no connection is held idle across a long-running tool process.
    """
    import traceback as _traceback
    log_path: Path | None = None

    def _fail(msg: str) -> None:
        """Mark run failed; always uses a fresh short-lived session with retry."""
        logger.error("Rescue run %s failed: %s", run_id, msg.splitlines()[0])
        if log_path is not None:
            try:
                with open(log_path, "ab") as lf:
                    _write_log_line(lf, f"\nFATAL: {msg}")
                _refresh_db_log(run_id, log_path, session_factory)
            except Exception:
                pass
        delay = 1.0
        for attempt in range(1, 6):
            try:
                sess = session_factory()
                try:
                    run_row = sess.get(RescueRun, run_id)
                    if run_row and run_row.status == "running":
                        run_row.status = "failed"
                        run_row.completed_at = naive_utcnow()
                        if log_path is None:
                            run_row.log = (run_row.log or "") + f"\nFATAL: {msg}\n"
                        sess.commit()
                finally:
                    sess.close()
                return
            except Exception:
                if attempt == 5:
                    logger.error("Rescue run %s: could not write failure status after 5 attempts",
                                 run_id, exc_info=True)
                    return
                time.sleep(delay)
                delay = min(delay * 2, 15.0)

    try:
        # --- Read initial data in a short-lived session, then close it ---
        # Keeping a session open for the life of a multi-hour tool run risks
        # OperationalError when Postgres restarts or kills the idle connection.
        _sess = session_factory()
        try:
            run = _sess.get(RescueRun, run_id)
            if run is None:
                return
            action = run.action
            run_drive_label = run.drive_label
            run_target_folder = run.target_folder
            disc = _sess.get(Disc, run.disc_id) if run.disc_id else None
            catalog = _sess.get(Catalog, disc.catalog_id) if (disc and disc.catalog_id) else None
            # Touch all column attributes while the session is live so that
            # their values are cached in Python memory and remain accessible
            # after the session is closed (detached instances retain loaded values).
            if disc:
                _ = (disc.id, disc.disc_fingerprint, disc.temp_name, disc.catalog_id,
                     disc.volume_label, disc.status, disc.rip_quality, disc.rip_method,
                     disc.type, disc.name_confirmed, disc.error_message, disc.needs_rerip,
                     disc.ripped_at, disc.raw_path)
            if catalog:
                _ = catalog.title, catalog.year
            # Determine whether this is the first time this drive has worked on
            # this disc's mapfile.  Used by _action_ddrescue to decide whether
            # to add -M (--retrim) to pass 2.
            is_new_drive = True
            if action == "ddrescue" and disc and run_drive_label:
                prior_runs = _sess.scalars(
                    sa_select(RescueRun)
                    .where(
                        RescueRun.disc_id == disc.id,
                        RescueRun.action == "ddrescue",
                        RescueRun.id != run_id,
                        RescueRun.cleared_at.is_(None),
                    )
                ).all()
                prior_drive_labels = {r.drive_label for r in prior_runs if r.drive_label}
                is_new_drive = run_drive_label not in prior_drive_labels
        finally:
            _sess.close()  # detaches disc/catalog; loaded column values remain usable

        rescue_dir = cfg.get("storage", {}).get("rescue_dir")
        drives = cfg.get("drives", [])

        # --- Validate pre-conditions (before log file exists) ---
        if not rescue_dir:
            env = cfg.get("environment", "dev")
            _fail(
                f"rescue_dir not configured — set storage.rescue_dir in "
                f"{env}.yaml on rimmer (e.g. /projects/dvd_rescue_work/{env})"
            )
            return
        if not disc:
            # Handle delete-disc clear_files: disc deleted before worker executed.
            if action == "clear_files" and run_target_folder:
                work_folder = Path(rescue_dir) / run_target_folder
                ok = True
                if work_folder.exists():
                    _log = work_folder / f"run_{run_id}.log"
                    with open(_log, "ab") as _lf:
                        _write_log_line(_lf, f"=== Rescue run {run_id}: action=clear_files (disc deleted) ===")
                        ok = _action_clear_files(run_id, work_folder, _log, _lf, session_factory)
                    if _log.exists():
                        _refresh_db_log(run_id, _log, session_factory)
                _write_final_status(run_id, session_factory, "done" if ok else "failed", None, False, None)
                if ok:
                    _remove_rescue_file(session_factory, folder=run_target_folder)
                logger.info("Rescue run %s finished: %s (disc deleted)", run_id, "done" if ok else "failed")
                return
            _fail("disc not found — disc_id missing on rescue run")
            return
        device_path = None
        if action != "clear_files":
            if not drives:
                _fail("No drives configured — check dev.yaml drives section on the ripper machine")
                return
            # Find the drive that holds the eligible disc by matching the label
            # recorded on the rescue run.  Never fall back to drives[0]: an empty
            # first drive would cause ddrescue / MakeMKV to target the wrong device.
            if not run_drive_label:
                _fail("rescue run has no drive_label — cannot determine which drive to use")
                return
            drive_cfg = next(
                (d for d in drives if d.get("label") == run_drive_label), None
            )
            if drive_cfg is None:
                _fail(
                    f"Drive '{run_drive_label}' not found in config drives list — "
                    f"check drives section on the ripper machine"
                )
                return
            device_path = drive_cfg.get("device")
            if not device_path:
                _fail(f"Drive '{run_drive_label}' has no device path in config")
                return

        # --- Create work folder and log file ---
        safe_fp = (disc.disc_fingerprint or "unknown").replace(":", "-")
        work_folder = Path(rescue_dir) / f"{disc.id}-{safe_fp}"
        try:
            work_folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _fail(f"Cannot create work folder {work_folder}: {exc}")
            return
        log_path = work_folder / f"run_{run_id}.log"

        iso_name = _build_iso_name(disc, catalog)
        iso_path = work_folder / iso_name

        final_status = "failed"
        iso_path_result = None
        fp_mismatch = False

        with open(log_path, "ab") as log_file:
            _write_log_line(log_file, f"=== Rescue run {run_id}: action={action} ===")
            if action == "clear_files":
                _write_log_line(log_file, f"disc_id={disc.id} work_folder={work_folder}")
            elif action == "make_iso_and_replace":
                _write_log_line(log_file, f"disc_id={disc.id} img={work_folder / f'{disc.id}.img'}")
            else:
                _write_log_line(log_file, f"disc_id={disc.id} device={device_path}")
                _write_log_line(log_file, f"iso_path={iso_path}")
            _write_log_line(log_file, "")

            try:
                if action == "clear_files":
                    ok = _action_clear_files(
                        run_id, work_folder, log_path, log_file, session_factory
                    )
                    final_status = "done" if ok else "failed"
                    if ok and disc:
                        _stamp_cleared_at(disc.id, session_factory, exclude_run_id=run_id)

                elif action == "ddrescue":
                    img_path = work_folder / f"{disc.id}.img"
                    map_path = work_folder / f"{disc.id}.map"
                    ok = _action_ddrescue(
                        run_id, device_path, img_path, map_path, work_folder,
                        log_file, session_factory, cancelled,
                        is_new_drive=is_new_drive,
                        cfg=cfg,
                    )
                    final_status = "done" if ok else "failed"
                    if ok and img_path.exists():
                        try:
                            iso_path_result = img_path.relative_to(Path(rescue_dir))
                        except ValueError:
                            iso_path_result = img_path

                elif action == "make_iso_and_replace":
                    img_path = work_folder / f"{disc.id}.img"
                    map_path = work_folder / f"{disc.id}.map"
                    ok = _action_make_iso_and_replace(
                        run_id, disc.id, work_folder, img_path, map_path,
                        disc, catalog, log_file, session_factory, cancelled, cfg,
                        device_path=device_path,
                    )
                    final_status = "done" if ok else "failed"

                else:
                    _write_log_line(log_file, f"ERROR: unknown action {action!r}")
                    final_status = "failed"

            except Exception as exc:
                tb = _traceback.format_exc()
                _write_log_line(log_file, f"\nFATAL: {exc}\n{tb}")
                logger.exception("Rescue run %s: error in action %s", run_id, action)
                final_status = "failed"

        if cancelled.is_set():
            final_status = "cancelled"

        # Update rescue_files row based on outcome.
        if action in ("ddrescue", "make_iso_and_replace"):
            if work_folder.exists():
                _upsert_rescue_file(disc.id, cfg.get("environment", "dev"), work_folder.name, rescue_dir, session_factory)
        elif action == "clear_files" and final_status == "done":
            _remove_rescue_file(session_factory, disc_id=disc.id)

        # Refresh log one final time, then persist final status.
        if log_path and log_path.exists():
            _refresh_db_log(run_id, log_path, session_factory)
        _write_final_status(run_id, session_factory, final_status,
                            iso_path_result, fp_mismatch, log_path)
        logger.info("Rescue run %s finished: %s", run_id, final_status)

    except Exception as exc:
        tb = _traceback.format_exc()
        logger.exception("Rescue run %s: unexpected error", run_id)
        _fail(f"Unexpected error: {exc}\n{tb}")
    finally:
        with _active_lock:
            _active.pop(run_id, None)


def _finish_run(session, run: RescueRun, status: str, error_msg: str) -> None:
    run.status = status
    run.completed_at = naive_utcnow()
    session.commit()
    logger.warning("Rescue run %s finished early: %s — %s", run.id, status, error_msg)


def _action_makemkv(
    run_id: int,
    source_type: str,  # "disc" or "iso"
    source: str,
    iso_path: Path,
    work_folder: Path,
    disc,
    log_file,
    session_factory,
    cancelled: threading.Event,
    cfg: dict,
) -> tuple[bool, Path | None, bool]:
    """
    Run makemkvcon backup (from device or image file).
    MakeMKV v2.0 writes the ISO directly to the given path; no mkisofs step.
    Returns (success, final_iso_path, fingerprint_mismatch).
    """
    tmp_iso = work_folder / f"makemkv_tmp_{run_id}.iso"

    # Remove stale temp ISOs from prior runs so MakeMKV never sees an existing file.
    for stale in work_folder.glob("makemkv_tmp_*.iso"):
        if stale != tmp_iso:
            try:
                stale.unlink()
                _write_log_line(log_file, f"Removed stale temp file: {stale.name}")
            except Exception as exc:
                _write_log_line(log_file, f"Warning: could not remove {stale.name}: {exc}")

    if source_type == "disc":
        try:
            from ripper_service.makemkv_worker import find_disc_index
            disc_index = find_disc_index(source)
        except Exception as exc:
            _write_log_line(log_file, f"ERROR: could not find MakeMKV disc index: {exc}")
            return False, None, False
        if disc_index is None:
            _write_log_line(
                log_file,
                f"ERROR: device {source!r} not found in MakeMKV drive list\n"
                f"  Run `makemkvcon -r info disc:9999` to verify MakeMKV can see the drive.\n"
                f"  Ensure the device path in dev.yaml matches what MakeMKV reports.",
            )
            return False, None, False
        mkv_source = f"disc:{disc_index}"
    else:
        mkv_source = f"iso:{source}"

    _write_log_line(log_file, f"=== makemkvcon backup {mkv_source} -> {tmp_iso} ===")
    mkv_cmd = ["makemkvcon", "backup", "--decrypt", mkv_source, str(tmp_iso)]
    rc, was_cancelled = _stream_subprocess(
        run_id, mkv_cmd, log_file, session_factory, cancelled,
        output_bytes_path=tmp_iso,
    )
    if was_cancelled:
        return False, None, False

    # makemkvcon always exits 0; detect failure by scanning the log tail.
    with open(log_file.name, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 65536))
        tail = f.read().decode("utf-8", errors="replace")
    backup_failed = "Backup failed" in tail
    if backup_failed or rc != 0:
        _write_log_line(log_file, f"MakeMKV failed (Backup failed detected={backup_failed}, rc={rc})")
        return False, None, False

    if not tmp_iso.exists() or tmp_iso.stat().st_size == 0:
        _write_log_line(log_file, "ERROR: MakeMKV produced no output file")
        return False, None, False

    # Move tmp ISO to the final named path.
    if iso_path.is_dir():
        shutil.rmtree(str(iso_path))
    elif iso_path.exists():
        iso_path.unlink()
    tmp_iso.rename(iso_path)
    _write_log_line(log_file, f"Renamed to: {iso_path.name}")
    _update_output_bytes(run_id, iso_path, session_factory)

    # Fingerprint verification.
    fp_mismatch = False
    if disc.disc_fingerprint and iso_path.exists():
        try:
            computed_fp = compute_dvd_id(str(iso_path))
            if computed_fp and computed_fp != disc.disc_fingerprint:
                fp_mismatch = True
                msg = (
                    f"\nRescued ISO fingerprint differs from the stored disc fingerprint; "
                    f"this can happen with some discs. Stored fingerprint unchanged.\n"
                    f"  Stored:   {disc.disc_fingerprint}\n"
                    f"  Rescued:  {computed_fp}\n"
                )
                _write_log_line(log_file, msg)
                logger.info("Rescue run %s: fingerprint differs (informational): %s", run_id, msg.strip())
            else:
                _write_log_line(log_file, f"Fingerprint verified: {computed_fp}")
        except Exception as exc:
            _write_log_line(log_file, f"Warning: fingerprint check failed: {exc}")

    _write_log_line(log_file, f"\nISO ready: {iso_path}")
    return True, iso_path, fp_mismatch


def _stamp_cleared_at(
    disc_id: int,
    session_factory,
    exclude_run_id: int | None = None,
) -> None:
    """Set cleared_at = now on all uncleared runs for disc_id.

    exclude_run_id: the run currently executing (clear_files or make_iso)
    so it doesn't mark itself as cleared.
    """
    from sqlalchemy import select as _select
    sess = session_factory()
    try:
        q = _select(RescueRun).where(
            RescueRun.disc_id == disc_id,
            RescueRun.cleared_at.is_(None),
        )
        if exclude_run_id is not None:
            q = q.where(RescueRun.id != exclude_run_id)
        now = naive_utcnow()
        for rr in sess.scalars(q).all():
            rr.cleared_at = now
        sess.commit()
    except Exception:
        logger.warning("Failed to stamp cleared_at for disc %s", disc_id, exc_info=True)
    finally:
        sess.close()


def _action_clear_files(
    run_id: int,
    work_folder: "Path",
    log_path: "Path",
    log_file,
    session_factory,
) -> bool:
    """Delete the per-disc work folder and log what was removed.

    Syncs the deletion log to the DB before rmtree so the pane shows what
    was cleared even though the log file is inside the folder being deleted.
    """
    _write_log_line(log_file, f"=== Clearing rescue folder: {work_folder} ===")

    # List items excluding the current run's log file (created moments ago).
    items = [item for item in sorted(work_folder.iterdir()) if item != log_path]
    if not items:
        _write_log_line(log_file, "No prior rescue files found — nothing to clear.")
    else:
        for item in items:
            kind = "dir" if item.is_dir() else "file"
            size_str = ""
            if item.is_file():
                try:
                    size_str = f" ({item.stat().st_size:,} bytes)"
                except OSError:
                    pass
            _write_log_line(log_file, f"  {kind}: {item.name}{size_str}")
        _write_log_line(log_file, f"Removing {len(items)} item(s).")

    # Sync to DB BEFORE deletion — log_path lives inside work_folder.
    log_file.flush()
    _refresh_db_log(run_id, log_path, session_factory)

    try:
        shutil.rmtree(str(work_folder))
    except Exception as exc:
        logger.error("clear_files run %s: rmtree failed: %s", run_id, exc)
        return False

    # work_folder (including log_path) is now gone.
    return True


def _write_rescue_unreadable_bytes(run_id: int, map_path: Path, session_factory) -> int | None:
    """Parse mapfile and write ddrescue_unreadable_bytes; return the value or None."""
    info = _parse_mapfile(map_path)
    if info is None:
        return None
    unreadable = info["total_bytes"] - info["rescued_bytes"]
    sess = session_factory()
    try:
        rr = sess.get(RescueRun, run_id)
        if rr:
            rr.ddrescue_unreadable_bytes = unreadable
            sess.commit()
    except Exception:
        logger.warning("Failed to write ddrescue_unreadable_bytes for run %s", run_id, exc_info=True)
    finally:
        sess.close()
    return unreadable


def _action_dvdbackup_from_image(
    run_id: int,
    disc_id: int,
    img_path: Path,
    work_folder: Path,
    iso_path: Path,
    disc,
    log_file,
    session_factory,
    cancelled: threading.Event,
) -> tuple[bool, "Path | None", bool, bool]:
    """Decrypt ddrescue .img via dvdbackup, then pack with mkisofs.

    Steps inside this call:
      a. dvdbackup -M -i <img> -o <tmp_dir> -n <label>
      b. mkisofs -dvd-video -V <label> -o <iso_path> <tmp_dir/<label>>
      c. Fingerprint check (informational only).

    Returns (success, iso_path_on_success, fp_mismatch, try_makemkv_fallback).
    try_makemkv_fallback=True when dvdbackup or mkisofs failed — the
    caller should then try MakeMKV from the rescue image instead.
    """
    from ripper_service.rip_worker import sanitize_volume_label

    disc_label = (
        disc.volume_label
        if hasattr(disc, "volume_label") and disc.volume_label
        else f"disc_{disc_id}"
    )
    vol_label = sanitize_volume_label(disc_label)

    # Remove any stale dvdbackup temp folder for this run from a prior attempt.
    tmp_dir = work_folder / f"dvdbackup_tmp_{run_id}"
    if tmp_dir.exists():
        shutil.rmtree(str(tmp_dir))
        _write_log_line(log_file, f"Removed stale temp folder: {tmp_dir.name}")

    # --- dvdbackup decrypt ---
    _write_log_line(log_file, f"\n=== dvdbackup -p -M -i {img_path.name} -o {tmp_dir.name} ===")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dvd_cmd = [
        "dvdbackup", "-p", "-M",
        "-i", str(img_path),
        "-o", str(tmp_dir),
        "-n", disc_label,
    ]
    # Size-based fallback progress: injected every 10s in case -p is unavailable or silent.
    _img_size = img_path.stat().st_size if img_path.exists() else 0

    def _dvd_progress_line():
        try:
            copied = sum(
                f.stat().st_size for f in tmp_dir.rglob("*") if f.is_file()
            ) if tmp_dir.exists() else 0
            if _img_size > 0:
                pct = min(99, int(copied * 100 / _img_size))
                return (
                    f"  Copied {copied / 1024**3:.2f} GB"
                    f" of ~{_img_size / 1024**3:.2f} GB ({pct}%)"
                )
            return f"  Copied {copied / 1024**3:.2f} GB"
        except Exception:
            return None

    rc, was_cancelled = _stream_subprocess(
        run_id, dvd_cmd, log_file, session_factory, cancelled,
        cwd=str(work_folder),
        periodic_fn=_dvd_progress_line,
        periodic_interval=10.0,
    )
    if was_cancelled:
        return False, None, False, False
    if rc != 0:
        _write_log_line(log_file, f"ERROR: dvdbackup failed (rc={rc}) — will try MakeMKV from image")
        return False, None, False, True

    # dvdbackup -n <label> writes to tmp_dir/<label>/; fall back to tmp_dir root.
    source_dir = tmp_dir / disc_label
    if not source_dir.is_dir():
        source_dir = tmp_dir

    # --- mkisofs pack ---
    _write_log_line(log_file, f"\n=== mkisofs -dvd-video → {iso_path.name} ===")
    mkisofs_cmd = [
        "mkisofs", "-dvd-video",
        "-V", vol_label,
        "-o", str(iso_path),
        str(source_dir),
    ]
    rc2, was_cancelled2 = _stream_subprocess(
        run_id, mkisofs_cmd, log_file, session_factory, cancelled,
        cwd=str(work_folder),
        output_bytes_path=iso_path,
    )
    if was_cancelled2:
        return False, None, False, False
    if rc2 != 0:
        _write_log_line(log_file, f"ERROR: mkisofs failed (rc={rc2})")
        return False, None, False, True  # dvdbackup ok, mkisofs failed
    if not iso_path.exists() or iso_path.stat().st_size == 0:
        _write_log_line(log_file, "ERROR: mkisofs produced no output file")
        return False, None, False, True  # dvdbackup ok, mkisofs failed

    # Completeness check: even if mkisofs exits 0, the ISO may be missing
    # title VOBs that dvdbackup silently failed to copy.  source_dir still
    # exists here (removed below on success), so the structure check is valid.
    img_size: "int | None" = None
    try:
        img_size = img_path.stat().st_size
    except OSError:
        pass
    complete, reason = check_iso_completeness(str(iso_path), str(source_dir), disc_size_bytes=img_size)
    if not complete:
        _write_log_line(log_file, f"ERROR: ISO completeness check failed: {reason}")
        logger.warning("Rescue run %s: incomplete ISO: %s", run_id, reason)
        return False, None, False, True  # treat as mkisofs failed so caller can try MakeMKV

    _update_output_bytes(run_id, iso_path, session_factory)

    # Remove temp folder now that the ISO is built.
    try:
        shutil.rmtree(str(tmp_dir))
    except Exception as exc:
        _write_log_line(log_file, f"Warning: could not remove temp folder {tmp_dir.name}: {exc}")

    # Fingerprint check — informational only, never fails the run.
    fp_mismatch = False
    if disc.disc_fingerprint and iso_path.exists():
        try:
            computed_fp = compute_dvd_id(str(iso_path))
            if computed_fp and computed_fp != disc.disc_fingerprint:
                fp_mismatch = True
                msg = (
                    f"\nRescued ISO fingerprint differs from the stored disc fingerprint; "
                    f"this can happen with some discs. Stored fingerprint unchanged.\n"
                    f"  Stored:   {disc.disc_fingerprint}\n"
                    f"  Rescued:  {computed_fp}\n"
                )
                _write_log_line(log_file, msg)
                logger.info(
                    "Rescue run %s: fingerprint differs (informational): %s",
                    run_id, msg.strip(),
                )
            else:
                _write_log_line(log_file, f"Fingerprint verified: {computed_fp}")
        except Exception as exc:
            _write_log_line(log_file, f"Warning: fingerprint check failed: {exc}")

    return True, iso_path, fp_mismatch, False


def _action_make_iso_and_replace(
    run_id: int,
    disc_id: int,
    work_folder: Path,
    img_path: Path,
    map_path: Path,
    disc,
    catalog,
    log_file,
    session_factory,
    cancelled: threading.Event,
    cfg: dict,
    device_path: str | None = None,
) -> bool:
    """Decrypt ddrescue image → ISO, then replace the existing rip.

    Both paths write the ISO to the rescue disk first (fast local I/O), then
    copy to the datastore in one sequential pass.  Decrypting directly to NFS
    is avoided because the previous two-phase algorithm's random writes over
    NFS were very slow (~4–5 h for an 8 GB disc vs ~20 min on local disk).

    Primary path: libdvdcss single-pass sequential decrypt on rescue disk.
    Fallback: dvdbackup + mkisofs -dvd-video on rescue disk.
    MakeMKV backup (iso: source) is not used — it only accepts disc: sources.

    Steps:
      1. Build ISO on rescue disk: libdvdcss (primary) or dvdbackup+mkisofs (fallback).
      2. Write ddrescue_unreadable_bytes from mapfile; determine quality.
      3. Copy ISO from rescue disk to datastore (.tmp → rename).
      4. Invalidate existing encode jobs, update Disc fields, queue new encode jobs.
      5. Write rescue_imported log event; delete rescue-disk ISO; cleanup img+map if clean.
    """
    if not img_path.exists():
        _write_log_line(log_file, "ERROR: ddrescue image not found — run ddrescue first")
        return False

    # Prepare datastore destination.
    datastore_root = cfg["storage"]["datastore_root"]
    dest_dir = get_store_path(cfg, "dvd_store", "raw", str(disc_id))
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _write_log_line(log_file, f"ERROR: cannot create dest dir {dest_dir}: {exc}")
        return False

    from common.disc_paths import sanitize_iso_name as _sanitize_iso_name
    final_stem = _sanitize_iso_name(disc.temp_name) if disc.temp_name else f"disc_{disc_id}"
    dest_iso = dest_dir / f"{final_stem}.iso"

    # Rescue-disk ISO path used by the dvdbackup fallback path.
    iso_name = _build_iso_name(disc, catalog)
    iso_path = work_folder / iso_name

    # Clean up stale artifacts from prior failed attempts before retrying.
    for stale in list(work_folder.glob("dvdbackup_tmp_*/")):
        try:
            shutil.rmtree(str(stale))
            _write_log_line(log_file, f"Removed stale temp folder: {stale.name}")
        except Exception:
            pass
    for stale in list(work_folder.glob("makemkv_tmp_*.iso")):
        try:
            stale.unlink()
            _write_log_line(log_file, f"Removed stale MakeMKV temp: {stale.name}")
        except Exception:
            pass
    if iso_path.exists():
        try:
            iso_path.unlink()
            _write_log_line(log_file, f"Removed stale ISO: {iso_path.name}")
        except Exception:
            pass

    # Snapshot existing ISOs before any new ISO is written (for cleanup in Step 3).
    old_isos = list(dest_dir.glob("*.iso"))

    # --- Step 1/5: Build ISO ---
    _write_log_line(log_file, "Step 1/5: Decrypting rescue image (libdvdcss)…")
    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    iso_path_result: "Path | None" = None
    fp_mismatch = False
    decrypt_primary_ok = False

    # Primary: libdvdcss decrypt → rescue disk (fast sequential local I/O)
    try:
        from common.dvd_decrypt import decrypt_dvd_image as _dvd_decrypt, DecryptCancelled

        def _log(msg: str) -> None:
            _write_log_line(log_file, msg)

        # Run periodic DB refresh in a background thread while decrypt runs
        # (pure Python function, not a subprocess).
        _stop_refresh = threading.Event()

        def _do_refresh() -> None:
            while not _stop_refresh.wait(2.0):
                _refresh_db_log(run_id, Path(log_file.name), session_factory)

        _refresh_thread = threading.Thread(target=_do_refresh, daemon=True)
        _refresh_thread.start()
        try:
            _dvd_decrypt(img_path, iso_path, log_fn=_log, cancelled=cancelled)
            decrypt_primary_ok = True
        except DecryptCancelled:
            _write_log_line(log_file, "  Decryption cancelled.")
        except Exception as exc:
            _write_log_line(log_file, f"  libdvdcss decryption failed: {exc}")
        finally:
            _stop_refresh.set()
            _refresh_thread.join(timeout=5)
            _refresh_db_log(run_id, Path(log_file.name), session_factory)
    except ImportError:
        _write_log_line(log_file, "  common.dvd_decrypt unavailable — trying fallback")

    if cancelled.is_set():
        return False

    if decrypt_primary_ok:
        iso_path_result = iso_path
        _write_log_line(log_file, "Step 1/5: Done (libdvdcss).")
    else:
        # Fallback: dvdbackup + mkisofs -dvd-video on the rescue disk
        _write_log_line(log_file, "Step 1/5: Trying fallback: dvdbackup + mkisofs -dvd-video…")
        _refresh_db_log(run_id, Path(log_file.name), session_factory)
        ok, iso_path_result, fp_mismatch, _ = _action_dvdbackup_from_image(
            run_id, disc_id, img_path, work_folder, iso_path,
            disc, log_file, session_factory, cancelled,
        )
        if cancelled.is_set():
            return False
        if not ok:
            _write_log_line(log_file, "Step 1/5: Both decryption methods failed.")
            return False
        _write_log_line(log_file, "Step 1/5: Done (dvdbackup fallback).")

    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    _write_log_line(log_file, "Step 2/5: Calculating rescue quality…")
    unreadable = _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
    rip_quality = "clean" if unreadable == 0 else "rescued"
    if unreadable is None:
        _write_log_line(log_file, "Warning: mapfile not found — using quality='rescued'")
        rip_quality = "rescued"
    method_label = "libdvdcss" if decrypt_primary_ok else "dvdbackup fallback"
    _write_log_line(log_file, f"  {method_label}: ddrescue_unreadable_bytes={unreadable}  rip_quality={rip_quality}")
    _write_log_line(log_file, "Step 2/5: Done.")
    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    _write_log_line(log_file, "Step 3/5: Copying ISO from rescue disk to datastore…")
    dest_tmp = dest_dir / f".{final_stem}.iso.tmp"

    # Both primary and fallback paths produce iso_path_result on the rescue disk.
    src_size = iso_path_result.stat().st_size
    _write_log_line(log_file, f"  {iso_path_result.name} → {dest_iso.name}  ({src_size:,} bytes)")
    _COPY_CHUNK = 32 * 1024 * 1024  # 32 MB
    copied = 0
    last_pct5 = -1
    _copy_t0 = time.monotonic()
    try:
        with open(str(iso_path_result), "rb") as _src, open(str(dest_tmp), "wb") as _dst:
            while True:
                chunk = _src.read(_COPY_CHUNK)
                if not chunk:
                    break
                _dst.write(chunk)
                copied += len(chunk)
                if src_size > 0:
                    pct5 = (copied * 100 // src_size // 5) * 5
                    if pct5 > last_pct5:
                        _elapsed = time.monotonic() - _copy_t0
                        _mbps = (copied / 1_048_576) / _elapsed if _elapsed > 0.1 else 0
                        _rem = src_size - copied
                        _eta_s = int(_rem / (_mbps * 1_048_576)) if _mbps > 0 else 0
                        _eta_m, _eta_s = divmod(_eta_s, 60)
                        _write_log_line(
                            log_file,
                            f"  copy: {pct5}%  "
                            f"{copied // 1_048_576}/{src_size // 1_048_576} MB  "
                            f"{_mbps:.1f} MB/s  ETA {_eta_m}:{_eta_s:02d}",
                        )
                        _refresh_db_log(run_id, Path(log_file.name), session_factory)
                        last_pct5 = pct5
    except OSError as exc:
        dest_tmp.unlink(missing_ok=True)
        _write_log_line(log_file, f"ERROR: copy failed: {exc}")
        return False

    if copied != src_size:
        dest_tmp.unlink(missing_ok=True)
        _write_log_line(log_file, f"ERROR: size mismatch after copy (src={src_size:,}, dst={copied:,})")
        return False

    try:
        dest_tmp.rename(dest_iso)
    except OSError as exc:
        dest_tmp.unlink(missing_ok=True)
        _write_log_line(log_file, f"ERROR: rename failed: {exc}")
        return False
    _write_log_line(log_file, f"  Copy complete: {dest_iso.stat().st_size:,} bytes")

    # Remove old ISOs that existed before this run (never touches dest_iso).
    for old in old_isos:
        if old != dest_iso:
            try:
                old.unlink()
                _write_log_line(log_file, f"  Deleted old ISO: {old.name}")
            except OSError as exc:
                _write_log_line(log_file, f"  Warning: could not delete old ISO {old.name}: {exc}")

    _write_log_line(log_file, "Step 3/5: Done.")
    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    # Analyze main-title loss using mapfile + installed ISO.
    _write_main_title_unreadable(run_id, map_path, dest_iso, session_factory, log_file)
    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    _write_log_line(log_file, "Step 4/5: Updating disc record and queuing encodes…")
    sess = session_factory()
    try:
        disc_row = sess.get(Disc, disc_id)
        if disc_row is None:
            _write_log_line(log_file, f"ERROR: disc {disc_id} vanished")
            return False

        relative_path = str(dest_dir.relative_to(Path(datastore_root)))
        disc_row.raw_path = relative_path
        disc_row.rip_quality = rip_quality
        disc_row.rip_method = "ddrescue"  # source is always the ddrescue image
        disc_row.status = DiscStatus.ripped
        disc_row.error_message = None
        disc_row.needs_rerip = False
        disc_row.ripped_at = naive_utcnow()
        # Rescue ISO is not from a RipJob; clear the pipeline pointer so the
        # catalogue reads from the rescue run, not a stale pipeline job.
        disc_row.installed_rip_job_id = None
        sess.commit()

        # Invalidate old encode jobs.
        n_inv, n_running = invalidate_encode_jobs_for_rerip(sess, disc_id, datastore_root)
        if n_inv:
            logger.info("Rescue make_iso: invalidated %d encode job(s) for disc %s", n_inv, disc_id)

        # Queue new encode jobs.
        try:
            if disc_row.name_confirmed and disc_row.type == DiscType.dvd:
                from common.disc_paths import rename_iso_at_lock
                rename_iso_at_lock(disc_id, disc_row.temp_name, disc_row.raw_path, datastore_root)
            n = create_encode_jobs(sess, disc_id, "dvd")
            if n:
                logger.info("Rescue make_iso: queued %d encode job(s) for disc %s", n, disc_id)
        except Exception:
            logger.exception("Rescue make_iso: encode job creation failed — replace stands")

        sess.commit()
    except Exception as exc:
        _write_log_line(log_file, f"ERROR: DB update failed: {exc}")
        return False
    finally:
        sess.close()
    _write_log_line(log_file, "Step 4/5: Done.")
    _refresh_db_log(run_id, Path(log_file.name), session_factory)

    _write_log_line(log_file, "Step 5/5: Writing log event and cleaning up…")
    try:
        # Determine existing rip lost bytes for the log detail.
        s2 = session_factory()
        try:
            from sqlalchemy import select as _sa_select
            last_rip = s2.scalars(
                _sa_select(RipJob)
                .where(RipJob.disc_id == disc_id)
                .order_by(RipJob.created_at.desc())
                .limit(1)
            ).first()
            existing_lost = last_rip.unreadable_bytes if last_rip else None
        finally:
            s2.close()
        detail = (
            f"rescue_bad={unreadable}; "
            f"existing_lost={existing_lost if existing_lost is not None else 'unknown'}; "
            f"previous status={disc.status.value if disc.status else 'unknown'}, "
            f"quality={disc.rip_quality if disc.rip_quality else 'unknown'}"
        )
        write_log_event(
            session_factory, "rescue_imported",
            drive_label=None, disc_id=disc_id,
            working_title=disc.temp_name or f"disc_{disc_id}",
            outcome=rip_quality, detail=detail,
        )
    except Exception:
        logger.warning("Rescue make_iso: log event failed", exc_info=True)

    # Cleanup: remove rescue-disk ISO (now used by both paths); remove img+map if clean.
    try:
        if iso_path_result and iso_path_result.exists():
            iso_path_result.unlink(missing_ok=True)
        if rip_quality == "clean":
            for f in [img_path, map_path]:
                if f.exists():
                    f.unlink(missing_ok=True)
                    _write_log_line(log_file, f"Removed (fully recovered): {f.name}")
            _stamp_cleared_at(disc_id, session_factory, exclude_run_id=run_id)
        else:
            _write_log_line(log_file, "Keeping disc.img + disc.map (rescued quality — further recovery possible)")
    except Exception as exc:
        _write_log_line(log_file, f"Warning: cleanup partial: {exc}")

    _write_log_line(log_file, f"\nISO replaced. rip_quality={rip_quality}")
    return True


def _run_ddrescuelog_summary(map_path: Path, log_file) -> None:
    """Append ddrescuelog -t summary to the log pane.

    Runs ddrescuelog only when the mapfile exists; falls back gracefully if
    ddrescuelog is not installed or fails.
    """
    import subprocess
    if not map_path.exists():
        return
    try:
        result = subprocess.run(
            ["ddrescuelog", "-t", str(map_path)],
            capture_output=True, text=True, timeout=10,
        )
        output = (result.stdout + result.stderr).strip()
        if output:
            _write_log_line(log_file, f"\n--- ddrescuelog -t ---\n{output}")
    except FileNotFoundError:
        _write_log_line(log_file, "(ddrescuelog not installed — mapfile summary skipped)")
    except Exception as exc:
        _write_log_line(log_file, f"(ddrescuelog -t failed: {exc})")


def _run_css_unlock_summary(
    disc_idx: int,
    run_id: int,
    work_folder: Path,
    log_file,
    session_factory,
    cancelled: threading.Event,
) -> bool:
    """Run MakeMKV CSS unlock (capture output); write one summary line to log_file.

    Full robot output goes to a side file in work_folder so the display pane
    never shows verbose SINFO/TINFO lines.  Returns True unless cancelled.
    """
    import subprocess as _sp

    cmd = ["makemkvcon", "-r", "info", f"disc:{disc_idx}"]
    _write_log_line(log_file, f"=== CSS unlock: {' '.join(cmd)} ===")

    if cancelled.is_set():
        return False

    try:
        result = _sp.run(cmd, capture_output=True, text=True, timeout=120)
    except _sp.TimeoutExpired:
        _write_log_line(log_file, "CSS unlock: timed out (continuing)")
        _refresh_db_log(run_id, Path(log_file.name), session_factory)
        return True
    except Exception as exc:
        _write_log_line(log_file, f"CSS unlock: error — {exc} (continuing)")
        _refresh_db_log(run_id, Path(log_file.name), session_factory)
        return True

    # Write full robot output to a side file; keep main log clean.
    side_log = work_folder / f"run_{run_id}_css_unlock.log"
    try:
        side_log.write_text(result.stdout or "", errors="replace")
    except Exception:
        pass

    # Extract disc name from MakeMKV robot output.
    # CINFO:2,0,"<name>" is the disc title; CINFO:28,0,"<name>" is the volume
    # label (fallback).  TINFO:0,27,0 is the output *filename* (e.g. B1_t00.mkv)
    # and must NOT be used here.
    disc_name = ""
    vol_label = ""
    for line in (result.stdout or "").splitlines():
        if not disc_name:
            m = re.match(r'^CINFO:2,0,"(.*)"', line)
            if m:
                disc_name = m.group(1)
        if not vol_label:
            m = re.match(r'^CINFO:28,0,"(.*)"', line)
            if m:
                vol_label = m.group(1)
    # MakeMKV reports "UNDEFINED" for some discs; fall back to volume label.
    if disc_name.upper() == "UNDEFINED":
        disc_name = ""
    display_name = disc_name or vol_label

    if result.returncode != 0:
        _write_log_line(
            log_file,
            f"Warning: CSS unlock exited rc={result.returncode} (continuing)",
        )
    elif display_name:
        _write_log_line(log_file, f"Drive unlocked: {display_name}")
    else:
        _write_log_line(log_file, "Drive unlocked")

    _refresh_db_log(run_id, Path(log_file.name), session_factory)
    return True


def _stream_subprocess_with_stall(
    run_id: int,
    cmd: list,
    log_file,
    session_factory,
    cancelled: threading.Event,
    img_path: Path,
    map_path: Path,
    stall_minutes: int,
) -> tuple[int, bool, bool]:
    """Run _stream_subprocess with an auto-stop stall monitor.

    If rescued bytes from the mapfile do not increase for stall_minutes, the
    monitor sends SIGINT to ddrescue (which saves the mapfile cleanly), logs
    a "Stopped" line, and sets the stall flag.

    Returns (returncode, was_cancelled, stall_stopped).
    stall_stopped=True means the run was stopped due to the stall timeout
    (not an error — treat the pass as done so the caller continues).
    """
    stall_triggered = threading.Event()
    monitor_stop = threading.Event()

    def _monitor():
        last_rescued: int | None = None
        last_increase_time = time.time()
        while not monitor_stop.is_set():
            monitor_stop.wait(60)  # poll every 60 seconds
            if monitor_stop.is_set():
                break
            info = _parse_mapfile(map_path)
            if info is None:
                continue
            current = info["rescued_bytes"]
            if last_rescued is None or current > last_rescued:
                last_rescued = current
                last_increase_time = time.time()
            else:
                elapsed = time.time() - last_increase_time
                if elapsed >= stall_minutes * 60:
                    with _active_lock:
                        entry = _active.get(run_id)
                        proc = entry["proc"] if entry else None
                    if proc and proc.poll() is None:
                        _write_log_line(
                            log_file,
                            f"\nStopped: no successful read for {stall_minutes} min",
                        )
                        try:
                            proc.send_signal(signal.SIGINT)
                        except Exception as exc:
                            logger.warning(
                                "Stall monitor (run %s): SIGINT failed: %s", run_id, exc
                            )
                    stall_triggered.set()
                    break

    t = threading.Thread(target=_monitor, daemon=True)
    t.start()
    try:
        rc, was_cancelled = _stream_subprocess(
            run_id, cmd, log_file, session_factory, cancelled,
            output_bytes_path=img_path, map_path=map_path,
            vts_img_path=img_path,
        )
    finally:
        monitor_stop.set()
        t.join(timeout=5)

    return rc, was_cancelled, stall_triggered.is_set()


def _action_ddrescue(
    run_id: int,
    device_path: str,
    img_path: Path,
    map_path: Path,
    work_folder: Path,
    log_file,
    session_factory,
    cancelled: threading.Event,
    is_new_drive: bool = False,
    cfg: dict | None = None,
) -> bool:
    """CSS unlock + two-pass ddrescue (fast copy + scrape, no retries).

    Pass 1: -n (no scrape/trim), fast copy of readable sectors.
    Pass 2: -d -r0 (direct I/O scrape, zero retries on bad sectors).
      If is_new_drive is True AND a mapfile already exists from a prior run,
      -M (--retrim) is added so the new drive re-attempts every sector that the
      previous drive marked as bad.  Without -M, ddrescue skips '-' sectors and
      a new drive finishes in seconds having read nothing new.

    CSS unlock: makemkvcon -r info disc:N authenticates the drive so ddrescue
    can read CSS-scrambled sectors without "Invalid field in CDB" errors.
    -b 2048 is required for optical media (kernel default is 512-byte sectors).
    --mapfile-interval=10 keeps the mapfile fresh for the progress panel.
    ddrescue_unreadable_bytes is written on success, failure, AND cancellation
    so drive pills always show the real figure.

    cfg: when provided, reads rescue.stall_stop_minutes (default 30) to auto-
    stop ddrescue if no bytes are recovered within that period.
    """
    stall_minutes = int(
        (cfg or {}).get("rescue", {}).get("stall_stop_minutes", 30)
    )
    # CSS unlock via MakeMKV drive info scan (output captured; only a summary
    # line goes to the display log — full robot output in a side file).
    disc_idx = None
    try:
        disc_idx = find_disc_index(device_path)
    except Exception as exc:
        _write_log_line(log_file, f"Warning: could not get MakeMKV disc index for CSS unlock: {exc}")

    if disc_idx is not None:
        ok_css = _run_css_unlock_summary(
            disc_idx, run_id, work_folder, log_file, session_factory, cancelled,
        )
        if not ok_css:
            _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
            _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
            return False
    else:
        _write_log_line(log_file, "Warning: CSS unlock skipped (drive index not found)")

    # Snapshot rescued bytes from any existing mapfile so the UI can compute
    # "recovered this run" = mapfile_rescued_bytes - rescued_bytes_start.
    start_rescued = 0
    if map_path.exists():
        _pre = _parse_mapfile(map_path)
        if _pre is not None:
            start_rescued = _pre["rescued_bytes"]
    _sess = session_factory()
    try:
        _r = _sess.get(RescueRun, run_id)
        if _r:
            _r.rescued_bytes_start = start_rescued
            _sess.commit()
    except Exception:
        pass
    finally:
        _sess.close()

    # Snapshot whether the mapfile already exists before pass 1 overwrites/creates
    # it. -M (--retrim) should only be used when failed areas in the mapfile came
    # from a prior run in a different drive — not when pass 1 just created the file.
    mapfile_preexisted = map_path.exists()

    _write_log_line(log_file, f"\n=== ddrescue pass 1 (fast copy) {device_path} -> {img_path} ===")
    cmd1 = [
        "ddrescue", "-b", "2048", "-n", "--mapfile-interval=10",
        str(device_path), str(img_path), str(map_path),
    ]
    rc1, was_cancelled, stall1 = _stream_subprocess_with_stall(
        run_id, cmd1, log_file, session_factory, cancelled,
        img_path, map_path, stall_minutes,
    )
    if was_cancelled:
        _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
        _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
        return False
    _run_ddrescuelog_summary(map_path, log_file)
    if stall1:
        _write_log_line(log_file, "Pass 1 stall-stopped — continuing to pass 2.")
    elif rc1 != 0:
        _write_log_line(log_file, f"\nERROR: ddrescue pass 1 failed (rc={rc1})")
        _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
        _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
        return False

    # -M (--retrim) re-marks all '-' (confirmed-bad) sectors as non-scraped so
    # the new drive gets a chance to read areas the previous drive gave up on.
    # Only use it when the mapfile existed BEFORE pass 1 (meaning it contains
    # failure data from a prior run) AND this is a different drive than last time.
    use_retrim = is_new_drive and mapfile_preexisted
    if use_retrim:
        _write_log_line(log_file, "New drive for this disc: re-trying all failed areas (-M --retrim)")
    else:
        _write_log_line(log_file, "Drive already used for this disc: no retrim")
    pass2_label = "retrim + scrape -d -r0" if use_retrim else "scrape -d -r0"
    _write_log_line(log_file, f"\n=== ddrescue pass 2 ({pass2_label}) {device_path} -> {img_path} ===")
    cmd2 = [
        "ddrescue", "-b", "2048", "-d", "-r0",
        *(["-M"] if use_retrim else []),
        "--mapfile-interval=10",
        str(device_path), str(img_path), str(map_path),
    ]
    rc2, was_cancelled2, stall2 = _stream_subprocess_with_stall(
        run_id, cmd2, log_file, session_factory, cancelled,
        img_path, map_path, stall_minutes,
    )
    if was_cancelled2:
        _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
        _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
        return False
    _run_ddrescuelog_summary(map_path, log_file)
    if stall2:
        _write_log_line(log_file, "Pass 2 stall-stopped — ddrescue run complete.")
    elif rc2 != 0:
        _write_log_line(log_file, f"\nERROR: ddrescue pass 2 failed (rc={rc2})")
        _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
        _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
        return False

    _write_log_line(log_file, f"ddrescue completed successfully (pass 1 rc={rc1}, pass 2 rc={rc2})")
    _write_rescue_unreadable_bytes(run_id, map_path, session_factory)
    _write_main_title_unreadable(run_id, map_path, img_path, session_factory, log_file)
    return True


def _parse_mapfile_unread_extents(map_path: Path) -> "list[tuple[int, int]] | None":
    """Return (start_byte, end_byte) pairs for all non-finished extents.

    Reads the ddrescue mapfile directly in Python rather than shelling out to
    ddrescuelog.  ddrescuelog's -b flag changes output units to sectors, which
    caused byte-offset mismatch and silently returned 0 for all cancelled runs.
    """
    _NON_FINISHED = {"?", "*", "/", "-"}
    extents: list[tuple[int, int]] = []
    try:
        with open(map_path, "r", errors="replace") as f:
            status_line_seen = False
            for line in f:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.split()
                if len(parts) < 3:
                    continue
                if not status_line_seen:
                    # First non-comment data line is the current-position status line,
                    # not a block entry — skip it.
                    status_line_seen = True
                    continue
                try:
                    pos = int(parts[0], 16)
                    size = int(parts[1], 16)
                    status = parts[2]
                except ValueError:
                    continue
                if status in _NON_FINISHED:
                    extents.append((pos, pos + size))
    except OSError:
        return None
    return extents


def _parse_vts_extents_from_isoinfo(img_path: Path) -> "list[tuple[int, int]] | None":
    """Run isoinfo on img_path and return main-title VOB extents.

    Returns None if isoinfo fails or the filesystem area of the image is not
    yet accessible (e.g. ddrescue has not yet read the volume descriptor area).
    Returns a list of (start_byte, end_byte) pairs for the largest VTS (the
    main feature).  An empty list means isoinfo ran but found no VOBs.
    """
    import subprocess
    if not img_path.exists():
        return None
    try:
        result = subprocess.run(
            ["isoinfo", "-l", "-i", str(img_path)],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None
    except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
        return None

    # Parse: "   -r-xr-xr-x 1 0 0 SIZE DATE [LBA 00]  VTS_01_1.VOB;1"
    vob_extents: dict[int, list[tuple[int, int]]] = {}
    for line in result.stdout.splitlines():
        fname_m = re.search(r"VTS_(\d+)_\d+\.VOB", line, re.IGNORECASE)
        if not fname_m:
            continue
        lba_m = re.search(r"\[\s*(\d+)\s+\w+\s*\]", line)
        if not lba_m:
            continue
        size_m = re.search(
            r"\s(\d{4,})\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|\d{4}-\d{2}-\d{2})",
            line,
        )
        if not size_m:
            continue
        try:
            vts_num = int(fname_m.group(1))
            lba = int(lba_m.group(1))
            vob_size = int(size_m.group(1))
        except ValueError:
            continue
        start_byte = lba * 2048
        end_byte = start_byte + vob_size
        if vts_num not in vob_extents:
            vob_extents[vts_num] = []
        vob_extents[vts_num].append((start_byte, end_byte))

    if not vob_extents:
        return None

    vts_sizes = {vts: sum(e - s for s, e in extents) for vts, extents in vob_extents.items()}
    main_vts = max(vts_sizes, key=vts_sizes.get)
    return vob_extents[main_vts]


def _intersect_unread_with_extents(
    unread_extents: "list[tuple[int, int]]",
    main_extents: "list[tuple[int, int]]",
) -> int:
    """Return the total bytes of unread_extents that overlap main_extents."""
    total_lost = 0
    for unread_start, unread_end in unread_extents:
        for vob_start, vob_end in main_extents:
            overlap_start = max(unread_start, vob_start)
            overlap_end = min(unread_end, vob_end)
            if overlap_start < overlap_end:
                total_lost += overlap_end - overlap_start
    return total_lost


def _analyze_main_title_loss(map_path: Path, img_path: Path) -> "int | None":
    """Compute unread bytes inside the disc's main feature (largest VTS).

    Returns:
        None  — analysis failed (tool not available, image unreadable, etc.)
        0     — main title intact (zero unread bytes in main feature)
        N > 0 — N bytes of main feature are unread
    """
    if not map_path.exists():
        return None
    unread_extents = _parse_mapfile_unread_extents(map_path)
    if unread_extents is None:
        return None
    if not unread_extents:
        return 0  # no unread bytes at all
    main_extents = _parse_vts_extents_from_isoinfo(img_path)
    if main_extents is None:
        return None
    return _intersect_unread_with_extents(unread_extents, main_extents)


def _filesystem_area_finished(map_path: Path, threshold: int = _ISOINFO_SAFE_BYTES) -> bool:
    """Conservative fallback: return True when [0, threshold) has no non-finished extents."""
    extents = _parse_mapfile_unread_extents(map_path)
    if extents is None:
        return False
    for start, _end in extents:
        if start < threshold:
            return False
    return True


def _isoinfo_deps_finished(map_path: Path, img_path: Path) -> bool:
    """Return True when the sectors that isoinfo depends on are all finished.

    Checks the primary volume descriptor area (sector 16 to terminator), the
    L-path table, the root directory extent, and the VIDEO_TS directory extent —
    all taken from the PVD and root directory of the image.  This is more precise
    than the 1 MiB gate: a disc whose directory records are in sectors 16–30 but
    has unread sectors in the 192–511 range (still within 1 MiB) will correctly
    return True here.

    Falls back to _filesystem_area_finished if the PVD cannot be parsed (e.g. the
    image is a small stub used in tests).
    """
    import struct as _struct

    _S = 2048

    unread = _parse_mapfile_unread_extents(map_path)
    if unread is None:
        return False
    if not unread:
        return True

    def _ok(start_byte: int, length: int) -> bool:
        end = start_byte + max(length, _S)
        for u_s, u_e in unread:
            if u_s < end and u_e > start_byte:
                return False
        return True

    def _lba_ok(lba: int, length: int = _S) -> bool:
        return _ok(lba * _S, length)

    # Sector 16 (PVD) must be finished before we try to read it.
    if not _lba_ok(16):
        return False

    try:
        with open(img_path, "rb") as _f:
            _f.seek(16 * _S)
            pvd = _f.read(_S)
    except OSError:
        return _filesystem_area_finished(map_path)

    if len(pvd) < _S or pvd[1:6] != b"CD001" or pvd[0] not in (1, 2):
        # Image is a stub or not yet written — fall back to conservative check.
        return _filesystem_area_finished(map_path)

    # Check descriptor sectors 16 to the terminator (type 255), max sector 32.
    for lba in range(17, 33):
        if not _lba_ok(lba):
            return False
        try:
            with open(img_path, "rb") as _f:
                _f.seek(lba * _S)
                desc_type = _f.read(1)
        except OSError:
            return False
        if desc_type and desc_type[0] == 255:
            break

    # Path table: size (LE) at PVD offset 132; LBA (LE) at offset 140.
    pt_size = _struct.unpack_from("<I", pvd, 132)[0]
    pt_lba = _struct.unpack_from("<I", pvd, 140)[0]
    if pt_lba > 0 and not _lba_ok(pt_lba, max(pt_size, _S)):
        return False

    # Root directory record embedded in PVD at offset 156.
    # LBA (LE) at 156+2 = 158; size (LE) at 156+10 = 166.
    root_lba = _struct.unpack_from("<I", pvd, 158)[0]
    root_size = _struct.unpack_from("<I", pvd, 166)[0]
    if not _lba_ok(root_lba, max(root_size, _S)):
        return False

    # Read root directory to find VIDEO_TS.
    try:
        with open(img_path, "rb") as _f:
            _f.seek(root_lba * _S)
            root_data = _f.read(max(root_size, _S))
    except OSError:
        return False

    pos = 0
    while pos < len(root_data):
        rec_len = root_data[pos]
        if rec_len == 0:
            pos = ((pos // _S) + 1) * _S
            if pos >= len(root_data):
                break
            continue
        if pos + rec_len > len(root_data):
            break
        name_len = root_data[pos + 32]
        if name_len > 0 and pos + 33 + name_len <= len(root_data):
            raw = root_data[pos + 33: pos + 33 + name_len]
            name = raw.decode("latin-1", errors="replace").split(";")[0].rstrip("\x00")
            if name == "VIDEO_TS":
                vts_lba = _struct.unpack_from("<I", root_data, pos + 2)[0]
                vts_size = _struct.unpack_from("<I", root_data, pos + 10)[0]
                if not _lba_ok(vts_lba, max(vts_size, _S)):
                    return False
                break
        pos += rec_len

    return True


def _get_or_cache_vts_extents(
    run_id: int,
    img_path: Path,
    map_path: Path,
    session_factory,
) -> "list[tuple[int, int]] | None":
    """Return cached main-title VTS extents, running isoinfo at most once per run.

    Safety checks before running isoinfo:
    1. The first _ISOINFO_SAFE_BYTES of the image must have no non-finished
       extents in the mapfile — otherwise isoinfo may see an incomplete
       directory tree and return wrong VOB locations.
    2. isoinfo is attempted at most once every _VTS_RETRY_INTERVAL seconds
       while the filesystem area is still being written.

    Once a successful result is cached in vts_extents_json, the DB is read on
    every call (fast path) and isoinfo is never run again for this run.

    Returns None while the filesystem area is not yet fully rescued or isoinfo
    fails; the caller shows "pending" and retries on the next poll.

    NOTE: _analyze_main_title_loss (end-of-run) always runs a fresh isoinfo
    directly — it deliberately does not use this cache.
    """
    import json
    # Fast path: return from DB if already cached.
    sess = session_factory()
    try:
        run = sess.get(RescueRun, run_id)
        if run is None:
            return None
        if run.vts_extents_json is not None:
            return [(s, e) for s, e in json.loads(run.vts_extents_json)]
    except Exception:
        return None
    finally:
        sess.close()

    # Throttle isoinfo attempts to once per _VTS_RETRY_INTERVAL.
    now = time.time()
    if now - _vts_extents_last_attempt.get(run_id, 0.0) < _VTS_RETRY_INTERVAL:
        return None

    # Run isoinfo; accept the result only when the sectors it depends on are
    # finished in the mapfile (PVD, path table, root dir, VIDEO_TS dir).
    extents = _parse_vts_extents_from_isoinfo(img_path)
    _vts_extents_last_attempt[run_id] = now
    if extents is None:
        return None  # isoinfo failed or not yet ready; retry after interval
    if not _isoinfo_deps_finished(map_path, img_path):
        return None  # directory sectors not yet rescued; retry

    extents_json = json.dumps(extents)
    sess = session_factory()
    try:
        run = sess.get(RescueRun, run_id)
        if run:
            run.vts_extents_json = extents_json
            sess.commit()
    except Exception:
        pass
    finally:
        sess.close()

    return extents


def _update_live_main_title(
    run_id: int,
    map_path: Path,
    img_path: Path,
    session_factory,
) -> None:
    """Intersect current mapfile unread extents with cached VTS extents and
    write the result to main_title_unreadable_bytes.

    Called on each mapfile update during a live ddrescue run.  Silently does
    nothing if the mapfile is unreadable or VTS extents are not yet available.
    The end-of-run _write_main_title_unreadable overwrites this with the final
    value once ddrescue finishes.
    """
    unread_extents = _parse_mapfile_unread_extents(map_path)
    if unread_extents is None:
        return

    main_extents = _get_or_cache_vts_extents(run_id, img_path, map_path, session_factory)
    if main_extents is None:
        return  # filesystem area not ready or throttled; will try again next poll

    result = 0 if not unread_extents else _intersect_unread_with_extents(unread_extents, main_extents)

    sess = session_factory()
    try:
        run = sess.get(RescueRun, run_id)
        if run:
            run.main_title_unreadable_bytes = result
            sess.commit()
    except Exception:
        logger.warning("Failed to write live main_title_unreadable_bytes for run %s", run_id, exc_info=True)
    finally:
        sess.close()


def _write_main_title_unreadable(
    run_id: int,
    map_path: Path,
    img_path: Path,
    session_factory,
    log_file,
) -> "int | None":
    """Compute and persist main_title_unreadable_bytes for a rescue run."""
    result = _analyze_main_title_loss(map_path, img_path)
    if result is None:
        _write_log_line(log_file, "(main-title analysis skipped — tool not available or image unreadable)")
        return None

    if result == 0:
        _write_log_line(log_file, "Main title: intact (0 unread bytes in main feature)")
    else:
        _write_log_line(log_file, f"Main title: {result:,} unread bytes in main feature")

    sess = session_factory()
    try:
        run = sess.get(RescueRun, run_id)
        if run:
            run.main_title_unreadable_bytes = result
            sess.commit()
    except Exception:
        logger.warning("Could not write main_title_unreadable_bytes for run %s", run_id, exc_info=True)
    finally:
        sess.close()
    return result


def _build_iso_name(disc, catalog) -> str:
    if catalog and catalog.title:
        title = catalog.title
        year = f" [{catalog.year}]" if catalog.year else ""
    else:
        title = disc.temp_name or f"disc_{disc.id}"
        year = ""
    safe_fp = (disc.disc_fingerprint or "unknown").replace(":", "-")
    # Sanitise title for filesystem use.
    for ch in r'\/:*?"<>|':
        title = title.replace(ch, "_")
    return f"{title}{year} ({safe_fp}).iso"
