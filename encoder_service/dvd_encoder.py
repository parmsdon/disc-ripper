"""
DVD encoding: ISO → MKV stream copy (extract), then MKV → H.264 MKV/MP4 (transcode).

Profiles:
  DVD Extract: ISO  → MKV via HandBrakeCLI x264.
              MakeMKV path (rip_method=makemkv, or fallback on any HB failure):
              makemkvcon extracts main title to temp MKV on datastore, then
              HandBrakeCLI re-encodes it with the same profile settings.
  DVD Plex:    MKV  → H.264 MKV via HandBrakeCLI preset
  DVD iPhone:  MKV  → H.264 MP4 via HandBrakeCLI preset

All public functions run in background threads; they manage their own DB
sessions and never raise — exceptions are caught, logged, and stored in
the job's error_message.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from sqlalchemy import select

from common.config import load_config
from common.disc_paths import encode_dir_name
from common.encode_queue import create_encode_jobs
from common.models import EncodeJob, JobStatus, naive_utcnow
from encoder_service import process_registry

logger = logging.getLogger(__name__)

MIN_ISO_SIZE = 100 * 1024 * 1024  # 100 MB — real DVDs are always larger

_DVD_PROGRESS_THROTTLE_SECONDS = 5.0

# HandBrake stdout: "Encoding: task 1 of 1, 12.50 % (195.23 fps, avg 192.10 fps, ETA 00h12m30s)"
_HB_PROGRESS_RE = re.compile(r"Encoding: task \d+ of \d+,\s+([\d.]+)\s*%", re.IGNORECASE)
_HB_ETA_RE = re.compile(r"ETA\s+(\d+)h(\d+)m(\d+)s", re.IGNORECASE)
# HandBrake scan output: "  + duration: HH:MM:SS"
_HB_DURATION_RE = re.compile(r"\+\s+duration:\s+(\d+):(\d+):(\d+)", re.IGNORECASE)

# libdvdread IFO read errors that indicate a corrupt/protected IFO structure
_DVDREAD_ERROR_PATTERNS = (
    "CHECK_VALUE failed",
    "Unable to read invalid PGC",
    "ifo_read.c",
    "ifo_types.h",
)

# MakeMKV ISO extraction
_MKV_TINFO_DURATION_RE = re.compile(r'^TINFO:(\d+),9,0,"(\d+):(\d+):(\d+)"')
_MKV_PRGV_RE = re.compile(r"^PRGV:(\d+),(\d+),(\d+)")
_MKV_PRGC_RE = re.compile(r'^PRGC:\d+,\d+,"([^"]*)"')
_MKV_EXTRACT_THROTTLE_SECONDS = 3.0
_MKV_EXTRACT_TIMEOUT = 7200

# HandBrake scan: "  + title N:" then "  + duration: HH:MM:SS"
_HB_TITLE_RE = re.compile(r'^\+\s+title\s+(\d+):', re.IGNORECASE)

# PAL discs run ~4% faster than their stated runtime (25 fps vs 24 fps film rate).
_PAL_SPEED_FACTOR = 0.96


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def is_valid_iso(iso_path: str) -> bool:
    """
    Returns True only if the file exists and is >= MIN_ISO_SIZE bytes.
    Logs a warning and returns False for missing or suspiciously small files.
    Never raises.
    """
    try:
        size = os.path.getsize(iso_path)
        if size < MIN_ISO_SIZE:
            logger.warning(
                "ISO %s too small (%d bytes) - likely test/fake file, skipping",
                iso_path, size,
            )
            return False
        return True
    except FileNotFoundError:
        logger.warning("ISO %s not found", iso_path)
        return False
    except Exception:
        logger.exception("is_valid_iso: unexpected error checking %s", iso_path)
        return False


def find_iso_path(datastore_root: str, disc_id: int, disc_fingerprint: str) -> str | None:
    """
    Locates the ISO for a disc.

    Primary:  <datastore_root>/dvd_store/raw/<disc_id>/<disc_fingerprint>.iso
    Fallback: any .iso file in that directory (logs a warning if >1 found).

    Returns the path string if found, None otherwise.
    """
    raw_dir = Path(datastore_root) / "dvd_store" / "raw" / str(disc_id)

    # Primary: fingerprint-named ISO written by the ripper.
    if disc_fingerprint:
        primary = raw_dir / f"{disc_fingerprint}.iso"
        if primary.exists():
            return str(primary)

    # Fallback: any .iso in the directory (handles renamed or legacy files).
    try:
        isos = sorted(raw_dir.glob("*.iso"))
        if isos:
            if len(isos) > 1:
                logger.warning(
                    "Multiple ISOs in %s - using %s", raw_dir, isos[0].name,
                )
            return str(isos[0])
    except Exception:
        logger.exception("find_iso_path: error scanning %s", raw_dir)

    logger.warning("No ISO found in %s (disc_id=%s, fingerprint=%s)", raw_dir, disc_id, disc_fingerprint)
    return None


# ---------------------------------------------------------------------------
# MakeMKV ISO extraction helpers
# ---------------------------------------------------------------------------

def _pick_main_title_by_runtime(
    titles: dict,
    runtime_minutes: int | None,
) -> int | None:
    """
    Given a dict of {title_id: duration_seconds}, return the best title.

    When runtime_minutes is known:
      - Ignore titles whose duration is under 50% of runtime.
      - For each remaining title compute the minimum of:
          |duration - runtime_secs| and |duration - runtime_secs * PAL_FACTOR|
      - Return the title with the smallest such distance.
      - If all titles are under 50%, fall back to longest.

    When runtime_minutes is None, return the longest title (original behaviour).
    """
    if not titles:
        return None

    if runtime_minutes is None:
        return max(titles, key=lambda tid: titles[tid])

    runtime_secs = runtime_minutes * 60
    pal_secs = runtime_secs * _PAL_SPEED_FACTOR
    min_secs = runtime_secs * 0.5

    candidates = {tid: secs for tid, secs in titles.items() if secs >= min_secs}
    if not candidates:
        logger.warning(
            "_pick_main_title_by_runtime: all titles under 50%% of runtime (%d min); "
            "falling back to longest",
            runtime_minutes,
        )
        candidates = titles

    def _dist(secs: int) -> float:
        return min(abs(secs - runtime_secs), abs(secs - pal_secs))

    best = min(candidates, key=lambda tid: _dist(candidates[tid]))
    logger.info(
        "_pick_main_title_by_runtime: runtime=%dmin, PAL=%.0fs; "
        "candidates=%s; chose title %s (%.0fs, dist=%.0fs)",
        runtime_minutes, pal_secs,
        {tid: f"{secs//3600}:{(secs%3600)//60:02d}:{secs%60:02d}" for tid, secs in sorted(candidates.items())},
        best, candidates[best], _dist(candidates[best]),
    )
    return best


def _makemkv_pick_main_title(iso_path: str, runtime_minutes: int | None = None) -> int | None:
    """
    Run 'makemkvcon -r info iso:<path>' and return the best title index.

    When runtime_minutes is provided, picks the title whose duration is
    closest to the runtime (allowing for PAL speed-up), ignoring titles
    under 50% of the runtime.  When runtime is unknown, picks the longest.

    Returns None if makemkvcon is unavailable or no titles are found.
    Never raises.
    """
    try:
        result = subprocess.run(
            ["makemkvcon", "-r", "info", f"iso:{iso_path}"],
            capture_output=True, text=True, timeout=120,
        )
    except FileNotFoundError:
        logger.error(
            "makemkvcon not found — MakeMKV is not installed on this machine; "
            "see DEPLOYMENT.md section 4.1 for install steps"
        )
        return None
    except Exception as exc:
        logger.warning("makemkvcon info failed: %s", exc)
        return None

    titles: dict[int, int] = {}
    for line in result.stdout.splitlines():
        m = _MKV_TINFO_DURATION_RE.match(line)
        if m:
            title_id = int(m.group(1))
            secs = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4))
            titles[title_id] = secs

    if not titles:
        logger.warning("makemkvcon info: no titles found in %s", iso_path)
        return None

    return _pick_main_title_by_runtime(titles, runtime_minutes)


def _hb_scan_title_durations(iso_path: str) -> dict | None:
    """
    Run 'HandBrakeCLI -t 0 --scan -i <iso>' and return {title_num: seconds}.
    Title numbers are 1-based (HandBrake convention).
    Returns None on failure (HandBrake unavailable, no titles found, etc).
    Never raises.
    """
    try:
        result = subprocess.run(
            ["HandBrakeCLI", "-t", "0", "--scan", "-i", iso_path],
            capture_output=True, text=True, timeout=120,
        )
    except FileNotFoundError:
        logger.error("HandBrakeCLI not found")
        return None
    except Exception as exc:
        logger.warning("HandBrake scan failed: %s", exc)
        return None

    # Scan output goes to stderr; stdout may be empty.
    output = result.stderr + result.stdout

    titles: dict[int, int] = {}
    current_title: int | None = None
    for line in output.splitlines():
        m = _HB_TITLE_RE.match(line.lstrip())
        if m:
            current_title = int(m.group(1))
            continue
        if current_title is not None:
            m = _HB_DURATION_RE.search(line)
            if m:
                secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
                titles[current_title] = secs
                current_title = None

    return titles if titles else None


def _run_makemkv_extract(
    iso_path: str,
    output_dir: str,
    title_id: int,
    job_id: int,
    session_factory,
) -> dict:
    """
    Run 'makemkvcon -r mkv iso:<path> <title_id> <output_dir>'.
    Returns {"success": bool, "log": str}.  Never raises.
    """
    command = [
        "makemkvcon", "-r", "--progress=-same",
        "mkv", f"iso:{iso_path}", str(title_id), output_dir,
    ]
    log_lines: list[str] = []
    last_update = 0.0
    current_stage = "Extracting"

    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        process_registry.register(job_id, proc)
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                log_lines.append(line)
                now = time.time()
                m = _MKV_PRGC_RE.match(line)
                if m:
                    current_stage = m.group(1) or current_stage
                    continue
                m = _MKV_PRGV_RE.match(line)
                if m and now - last_update >= _MKV_EXTRACT_THROTTLE_SECONDS:
                    overall = int(m.group(2))
                    max_val = int(m.group(3))
                    pct = int(overall / max_val * 100) if max_val > 0 else 0
                    _update_job_progress(
                        job_id, min(99, pct),
                        f"MakeMKV: {current_stage}" if current_stage else "MakeMKV extract",
                        session_factory,
                    )
                    last_update = now
            proc.wait()
        finally:
            process_registry.deregister(job_id)

        full_log = "\n".join(log_lines)
        session = session_factory()
        try:
            job = session.get(EncodeJob, job_id)
            if job is not None:
                job.log = full_log
                session.commit()
        finally:
            session.close()

        return {"success": proc.returncode == 0, "log": full_log}

    except Exception as exc:
        full_log = "\n".join(log_lines) + f"\n\nException: {exc}"
        logger.exception("_run_makemkv_extract crashed for job %s", job_id)
        return {"success": False, "log": full_log}


def encode_extract_makemkv(
    iso_path: str,
    output_path: str,
    tool_params: dict,
    job_id: int,
    session_factory,
    runtime_minutes: int | None = None,
) -> bool:
    """
    Two-stage extraction for discs that HandBrake cannot read directly:

    Stage 1: makemkvcon mkv extracts the main title to a temp MKV on the
    datastore (same filesystem as output; avoids large cross-fs copies to /tmp).

    Stage 2: HandBrakeCLI re-encodes that MKV using the same extract profile
    settings as the normal ISO path, writing to output_path.

    The temp MKV is deleted whether the encode succeeds or fails.  If
    HandBrake fails, the job is marked error with both the MakeMKV log and the
    HandBrake log combined.

    Returns True on success, False on any failure.  Never raises.
    """
    if not is_valid_iso(iso_path):
        _set_job_error(job_id, "Invalid/small ISO file", session_factory)
        return False

    output_dir = os.path.dirname(output_path)
    try:
        os.makedirs(output_dir, exist_ok=True)
    except Exception as exc:
        _set_job_error(job_id, f"Failed to create output directory: {exc}", session_factory)
        return False

    _update_job_progress(job_id, 0, "Scanning ISO with MakeMKV", session_factory)
    title_id = _makemkv_pick_main_title(iso_path, runtime_minutes=runtime_minutes)
    if title_id is None:
        _set_job_error(
            job_id, "makemkvcon info failed: could not identify main title",
            session_factory,
        )
        return False

    try:
        # Temp dir lives on the datastore so the extracted MKV (~4-8 GB) never
        # crosses filesystem boundaries before HandBrake reads it.
        with tempfile.TemporaryDirectory(dir=output_dir, prefix="discripper_mkv_") as tmp_dir:
            _update_job_progress(job_id, 0, "MakeMKV extract (stage 1/2)", session_factory)
            mkv_result = _run_makemkv_extract(iso_path, tmp_dir, title_id, job_id, session_factory)
            if not mkv_result["success"]:
                _set_job_error(job_id, "makemkvcon mkv exited non-zero", session_factory)
                return False

            mkv_files = sorted(Path(tmp_dir).glob("*.mkv"))
            if not mkv_files:
                _set_job_error(job_id, "makemkvcon produced no MKV file", session_factory)
                return False

            extracted_mkv = str(mkv_files[0])

            # Stage 2: encode the extracted MKV with HandBrakeCLI using the same
            # extract profile settings as the normal ISO path.
            _update_job_progress(job_id, 0, "Encoding (stage 2/2)", session_factory)
            hb_command = [
                "HandBrakeCLI",
                "-i", extracted_mkv,
                "-o", output_path,
                "-f", "av_mkv",
                "-e", tool_params.get("encoder", "x264"),
                "-q", str(tool_params.get("quality", 18)),
                "--all-audio",
                "--aencoder", "copy",
                "--audio-copy-mask", "aac,ac3,eac3,truehd,dts,dtshd,mp3,flac",
                "--audio-fallback", "ac3",
                "--all-subtitles",
            ] + tool_params.get("extra_args", [])

            hb_result = _run_handbrake(
                hb_command, job_id, "Encoding (stage 2/2)", session_factory,
            )
            if not hb_result["success"]:
                combined_log = (
                    "=== MakeMKV extraction ===\n" + mkv_result["log"]
                    + "\n\n=== HandBrake encode ===\n" + hb_result["log"]
                )
                _set_job_error(
                    job_id,
                    "HandBrake encode failed on MakeMKV-extracted MKV",
                    session_factory,
                    log=combined_log,
                )
                return False
        # temp dir and extracted MKV auto-deleted here

    except Exception as exc:
        _set_job_error(job_id, f"MakeMKV extract pipeline failed: {exc}", session_factory)
        return False

    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        _set_job_error(job_id, "Output file missing or empty after MakeMKV+HandBrake extract", session_factory)
        return False

    logger.info(
        "MakeMKV+HandBrake extract complete: %s -> %s (%d bytes)",
        iso_path, output_path, os.path.getsize(output_path),
    )
    return True


# ---------------------------------------------------------------------------
# HandBrake post-encode quality checks (used by encode_extract)
# ---------------------------------------------------------------------------

def _hb_scan_duration_seconds(log: str) -> int | None:
    """Parse expected title duration from HandBrake scan/encode log output."""
    m = _HB_DURATION_RE.search(log)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return None


def _get_output_duration_seconds(path: str) -> float | None:
    """Get actual media duration via ffprobe.  Returns None on failure."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            return float(result.stdout.strip())
    except Exception:
        pass
    return None


def _has_dvdread_errors(log: str) -> bool:
    """Return True if the HandBrake log contains libdvdread IFO read errors."""
    return any(pat in log for pat in _DVDREAD_ERROR_PATTERNS)


# ---------------------------------------------------------------------------
# Shared DB helpers
# ---------------------------------------------------------------------------

def _set_job_error(job_id: int, message: str, session_factory, log: str | None = None) -> None:
    session = session_factory()
    try:
        job = session.get(EncodeJob, job_id)
        if job is None or job.status != JobStatus.running:
            # Job was rolled back to queued by the shutdown handler; don't overwrite it.
            return
        job.status = JobStatus.error
        job.error_message = message[:1000]
        job.completed_at = naive_utcnow()
        if log is not None:
            job.log = log
        session.commit()
    except Exception:
        logger.exception("Failed to set error state on EncodeJob %s", job_id)
    finally:
        session.close()


def _update_job_progress(
    job_id: int, percent: int, stage: str, session_factory, eta_seconds: int | None = None
) -> None:
    session = session_factory()
    try:
        job = session.get(EncodeJob, job_id)
        if job is not None:
            job.progress_percent = percent
            job.progress_stage = stage
            job.eta_seconds = eta_seconds
            session.commit()
    except Exception:
        logger.exception("Failed to update progress for EncodeJob %s", job_id)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# HandBrake subprocess runner (shared by extract and transcode)
# ---------------------------------------------------------------------------

def _run_handbrake(
    command: list[str],
    job_id: int,
    stage: str,
    session_factory,
) -> dict:
    """
    Runs a HandBrakeCLI command, streams combined stdout/stderr, parses
    progress lines, and updates job progress at most every
    _DVD_PROGRESS_THROTTLE_SECONDS seconds.

    Returns {"success": bool, "log": str}. Never raises.
    """
    log_lines: list[str] = []
    last_update = 0.0

    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        process_registry.register(job_id, proc)
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                log_lines.append(line)
                now = time.time()
                if now - last_update >= _DVD_PROGRESS_THROTTLE_SECONDS:
                    m = _HB_PROGRESS_RE.search(line)
                    if m:
                        pct = min(99, int(float(m.group(1))))
                        eta_m = _HB_ETA_RE.search(line)
                        eta_secs = None
                        if eta_m:
                            eta_secs = (
                                int(eta_m.group(1)) * 3600
                                + int(eta_m.group(2)) * 60
                                + int(eta_m.group(3))
                            )
                        _update_job_progress(job_id, pct, stage, session_factory, eta_secs)
                        last_update = now

            proc.wait()
        finally:
            process_registry.deregister(job_id)

        full_log = "\n".join(log_lines)

        session = session_factory()
        try:
            job = session.get(EncodeJob, job_id)
            if job is not None:
                job.log = full_log
                session.commit()
        finally:
            session.close()

        return {"success": proc.returncode == 0, "log": full_log}

    except Exception as exc:
        full_log = "\n".join(log_lines) + f"\n\nException: {exc}"
        logger.exception("_run_handbrake crashed for job %s", job_id)
        return {"success": False, "log": full_log}


# ---------------------------------------------------------------------------
# Encode functions
# ---------------------------------------------------------------------------

def encode_extract(
    iso_path: str,
    output_path: str,
    tool_params: dict,
    job_id: int,
    session_factory,
    rip_method: str | None = None,
    runtime_minutes: int | None = None,
) -> bool:
    """
    Extracts the main DVD feature to MKV.

    For rip_method='makemkv' ISOs: uses makemkvcon mkv directly (HandBrake's
    libdvdread cannot parse MakeMKV's protected IFO structures).

    For other discs: uses HandBrakeCLI.  When runtime_minutes is known, pre-
    scans all titles with HandBrake and picks the one closest to the catalogue
    runtime (allowing for PAL speed-up), ignoring titles under 50% of runtime;
    otherwise uses --main-feature (HandBrake's internal longest-title pick).
    Any non-zero exit retries once with the MakeMKV+HandBrake path.  On exit 0,
    also retries on libdvdread IFO errors or if output duration < 50% of
    expected.

    Returns True on success, False on any failure.  Never raises.
    """
    if rip_method == "makemkv":
        return encode_extract_makemkv(
            iso_path, output_path, tool_params, job_id, session_factory,
            runtime_minutes=runtime_minutes,
        )

    if not is_valid_iso(iso_path):
        _set_job_error(job_id, "Invalid/small ISO file", session_factory)
        return False

    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
    except Exception as exc:
        _set_job_error(job_id, f"Failed to create output directory: {exc}", session_factory)
        return False

    # Choose title: when we have a catalogue runtime, pre-scan and pick the
    # title closest to it (PAL-aware).  Fall back to --main-feature when no
    # runtime is available so the behaviour is unchanged for unmatched discs.
    title_flag: list[str]
    if runtime_minutes is not None:
        hb_titles = _hb_scan_title_durations(iso_path)
        if hb_titles:
            chosen = _pick_main_title_by_runtime(hb_titles, runtime_minutes)
            title_flag = ["-t", str(chosen)] if chosen is not None else ["--main-feature"]
        else:
            logger.warning(
                "Encode job %s: HandBrake scan returned no titles; using --main-feature",
                job_id,
            )
            title_flag = ["--main-feature"]
    else:
        title_flag = ["--main-feature"]

    command = [
        "HandBrakeCLI",
        "-i", iso_path,
        *title_flag,
        "--no-dvdnav",
        "-o", output_path,
        "-f", "av_mkv",
        "-e", tool_params.get("encoder", "x264"),
        "-q", str(tool_params.get("quality", 18)),
        "--all-audio",
        "--aencoder", "copy",
        "--audio-copy-mask", "aac,ac3,eac3,truehd,dts,dtshd,mp3,flac",
        "--audio-fallback", "ac3",
        "--all-subtitles",
    ] + tool_params.get("extra_args", [])

    result = _run_handbrake(command, job_id, "Extracting main feature", session_factory)

    if not result["success"]:
        # Retry with the MakeMKV+HandBrake path after ANY HandBrake failure:
        # IFO errors, non-monotonic DTS, error 4, or any other non-zero exit.
        logger.warning(
            "Encode job %s: HandBrake extract failed (non-zero exit) "
            "— retrying with MakeMKV path",
            job_id,
        )
        _update_job_progress(
            job_id, 0, "Retrying with MakeMKV path", session_factory,
        )
        try:
            os.remove(output_path)
        except FileNotFoundError:
            pass
        return encode_extract_makemkv(
            iso_path, output_path, tool_params, job_id, session_factory,
            runtime_minutes=runtime_minutes,
        )

    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        _set_job_error(job_id, "Output file missing or empty after extract", session_factory)
        return False

    # Check 1: libdvdread IFO errors in log (may produce blank/corrupt output
    # despite exit 0, e.g. Hostel producing 57 blank frames).
    if _has_dvdread_errors(result["log"]):
        logger.warning(
            "Encode job %s: HandBrake reported libdvdread IFO errors — "
            "retrying with MakeMKV path",
            job_id,
        )
        _update_job_progress(job_id, 0, "Retrying with MakeMKV path (IFO error)", session_factory)
        try:
            os.remove(output_path)
        except FileNotFoundError:
            pass
        return encode_extract_makemkv(
            iso_path, output_path, tool_params, job_id, session_factory,
            runtime_minutes=runtime_minutes,
        )

    # Check 2: output duration < 50% of scan duration (catches blank-frame encodes).
    expected_secs = _hb_scan_duration_seconds(result["log"])
    if expected_secs and expected_secs > 0:
        actual_secs = _get_output_duration_seconds(output_path)
        if actual_secs is not None and actual_secs < expected_secs * 0.5:
            logger.warning(
                "Encode job %s: output duration %.0fs < 50%% of expected %ds "
                "— retrying with MakeMKV path",
                job_id, actual_secs, expected_secs,
            )
            _update_job_progress(
                job_id, 0, "Retrying with MakeMKV path (short output)", session_factory,
            )
            try:
                os.remove(output_path)
            except FileNotFoundError:
                pass
            return encode_extract_makemkv(
                iso_path, output_path, tool_params, job_id, session_factory,
                runtime_minutes=runtime_minutes,
            )

    logger.info(
        "DVD extract complete: %s -> %s (%d bytes)",
        iso_path, output_path, os.path.getsize(output_path),
    )
    return True


def encode_transcode(
    input_path: str,
    output_path: str,
    tool_params: dict,
    job_id: int,
    session_factory,
) -> bool:
    """
    Transcodes input_path to output_path using a HandBrake preset.
    Used for both DVD Plex and DVD iPhone profiles.
    Returns True on success, False on any failure. Never raises.
    """
    try:
        size = os.path.getsize(input_path)
        if size == 0:
            _set_job_error(job_id, f"Input file is empty: {input_path}", session_factory)
            return False
    except FileNotFoundError:
        _set_job_error(job_id, f"Input file not found: {input_path}", session_factory)
        return False
    except Exception as exc:
        _set_job_error(job_id, f"Failed to check input file: {exc}", session_factory)
        return False

    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
    except Exception as exc:
        _set_job_error(job_id, f"Failed to create output directory: {exc}", session_factory)
        return False

    preset = (tool_params or {}).get("preset", "")
    command = [
        "HandBrakeCLI",
        "-i", input_path,
        "-o", output_path,
        "--preset", preset,
    ] + (tool_params or {}).get("extra_args", [])

    result = _run_handbrake(
        command, job_id, f"Transcoding ({preset})", session_factory,
    )

    if not result["success"]:
        _set_job_error(
            job_id,
            f"HandBrakeCLI exited non-zero during transcode (preset: {preset!r})",
            session_factory,
        )
        return False

    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        _set_job_error(job_id, "Output file missing or empty after transcode", session_factory)
        return False

    logger.info(
        "DVD transcode complete: %s -> %s (%d bytes)",
        input_path, output_path, os.path.getsize(output_path),
    )
    return True


# ---------------------------------------------------------------------------
# Thread entry point
# ---------------------------------------------------------------------------

def encode_dvd_title(job_id: int, session_factory) -> None:
    """
    Thread entry point for DVD encoding.

    Loads the EncodeJob and extracts every needed ORM attribute as a plain
    Python value before session.close() (preventing DetachedInstanceError),
    then dispatches to encode_extract (DVD Extract profile, no dependency)
    or encode_transcode (DVD Plex / DVD iPhone, depends on extract).
    """
    cfg = load_config(os.environ.get("DISCRIPPER_ENV"))
    datastore_root = cfg["storage"]["datastore_root"]

    session = session_factory()
    try:
        job = session.get(EncodeJob, job_id)
        if job is None:
            logger.error("EncodeJob %s not found", job_id)
            return

        disc = job.disc
        if disc is None:
            _set_job_error(job_id, "No Disc linked to this encode job", session_factory)
            return

        # Snapshot all ORM attributes as plain Python before session close.
        profile_name          = job.profile.name
        tool_params           = json.loads(job.profile.tool_params or '{}')
        output_folder         = job.profile.output_folder
        depends_on_profile_id = job.profile.depends_on_profile_id
        disc_id               = job.disc_id
        disc_fingerprint      = disc.disc_fingerprint
        disc_temp_name        = disc.temp_name
        disc_rip_method       = disc.rip_method
        disc_runtime_minutes  = disc.catalog.runtime_minutes if disc.catalog else None

        dir_name = encode_dir_name(disc_temp_name, disc_id)

        is_extract = depends_on_profile_id is None

        if is_extract:
            iso_path = find_iso_path(datastore_root, disc_id, disc_fingerprint)
            if iso_path is None:
                _set_job_error(
                    job_id,
                    f"ISO not found for disc #{disc_id} (fingerprint={disc_fingerprint})",
                    session_factory,
                )
                return
            input_path = iso_path
            output_ext = "mkv"

        else:
            # Find the completed extract job for this disc — its output is our input.
            extract_job = session.scalars(
                select(EncodeJob).where(
                    EncodeJob.disc_id == disc_id,
                    EncodeJob.profile_id == depends_on_profile_id,
                    EncodeJob.status == JobStatus.done,
                )
            ).first()

            if extract_job is None:
                _set_job_error(
                    job_id,
                    f"Dependency extract job (profile_id={depends_on_profile_id}) "
                    f"not done for disc #{disc_id}",
                    session_factory,
                )
                return

            input_path = extract_job.output_path
            if not input_path:
                _set_job_error(
                    job_id, "Dependency extract job has no output_path recorded",
                    session_factory,
                )
                return

            # Output extension: MKV for presets that say so, MP4 for everything else
            # (e.g. Apple presets output M4V/MP4; HandBrake will write .mp4).
            preset = tool_params.get("preset", "")
            output_ext = "mkv" if "mkv" in preset.lower() else "mp4"

        output_dir  = Path(datastore_root) / output_folder / dir_name
        output_path = str(output_dir / f"movie.{output_ext}")

        os.makedirs(output_dir, exist_ok=True)

        job.status      = JobStatus.running
        job.started_at  = naive_utcnow()
        job.source_file = input_path
        job.output_path = output_path
        session.commit()

    finally:
        session.close()

    logger.info(
        "Starting DVD encode job %s (%s): %s -> %s",
        job_id, profile_name, input_path, output_path,
    )

    if is_extract:
        success = encode_extract(
            input_path, output_path, tool_params, job_id, session_factory,
            rip_method=disc_rip_method,
            runtime_minutes=disc_runtime_minutes,
        )
    else:
        success = encode_transcode(input_path, output_path, tool_params, job_id, session_factory)

    if success:
        session = session_factory()
        try:
            job = session.get(EncodeJob, job_id)
            if job is not None and job.status == JobStatus.running:
                job.status           = JobStatus.done
                job.completed_at     = naive_utcnow()
                job.progress_percent = 100
                session.commit()
            elif job is not None and job.status in (JobStatus.error, JobStatus.superseded):
                # Invalidated while this subprocess was running. Mark it exited,
                # delete the stale output, then unblock the held-back fresh job.
                job.completed_at = naive_utcnow()
                session.commit()
                try:
                    os.remove(output_path)
                except FileNotFoundError:
                    pass
                except Exception:
                    logger.warning("Could not delete stale encode output %s (job %s)", output_path, job_id)
                try:
                    Path(output_path).parent.rmdir()
                except OSError:
                    pass
                try:
                    n = create_encode_jobs(session, disc_id, "dvd")
                    if n:
                        logger.info(
                            "Queued %d fresh DVD encode job(s) for disc #%s after stale run exit",
                            n, disc_id,
                        )
                except Exception:
                    logger.exception(
                        "Failed to queue fresh DVD encode jobs for disc #%s after stale run exit", disc_id,
                    )
        except Exception:
            logger.exception("Failed to handle post-run state for EncodeJob %s", job_id)
        finally:
            session.close()
