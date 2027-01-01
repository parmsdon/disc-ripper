"""
DVD encoding: ISO → MKV stream copy (extract), then MKV → H.264 MKV/MP4 (transcode).

Profiles:
  DVD Extract: ISO → MKV via MakeMKV two-stage pipeline (all DVDs):
                 Stage 1: makemkvcon info selects main title by runtime.
                 Stage 2: makemkvcon mkv extracts to temp MKV on datastore.
                 Stage 3: HandBrakeCLI re-encodes the temp MKV.
               Fallback (if makemkvcon mkv fails, e.g. corrupted Chain Reaction
               VOBs): HandBrakeCLI encodes directly from the ISO using the
               MakeMKV-derived title number (+1 offset, HB is 1-based) with
               --cfr to regenerate monotonic timestamps.
               After encode: if runtime_minutes is known, ffprobe verifies the
               output duration is within 10% of expected (±PAL 4%); mismatches
               are marked as job errors.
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

# MakeMKV ISO extraction
_MKV_TINFO_DURATION_RE = re.compile(r'^TINFO:(\d+),9,0,"(\d+):(\d+):(\d+)"')
# Attribute 24 is the source disc title number (1-based VOB title on the disc),
# which is the correct value to pass to HandBrake -t.
_MKV_TINFO_DISC_TITLE_RE = re.compile(r'^TINFO:(\d+),24,0,"(\d+)"')
_MKV_PRGV_RE = re.compile(r"^PRGV:(\d+),(\d+),(\d+)")
_MKV_PRGC_RE = re.compile(r'^PRGC:\d+,\d+,"([^"]*)"')
_MKV_EXTRACT_THROTTLE_SECONDS = 3.0
_MKV_EXTRACT_TIMEOUT = 7200

# makemkvcon info can take several minutes on discs with many decoy titles.
_MKV_INFO_TIMEOUT = 1800  # 30 minutes

# PAL discs run ~4% faster than their stated runtime (25 fps vs 24 fps film rate).
_PAL_SPEED_FACTOR = 0.96

# Duration sanity check: output must be within this fraction of expected runtime.
_DURATION_TOLERANCE = 0.10

# MP4 mux failure: AC3 passthrough packet is corrupt.  Detected by pattern in
# HandBrake stderr; only triggers the retry for the DVD Plex profile.
_HB_AVFORMAT_MUX_RE = re.compile(
    r"ERROR: avformatMux:.*av_interleaved_write_frame failed",
)
# Retry audio args: stereo fdk_aac + AC3 re-encode at 5.1 / 448 kbps instead
# of the passthrough copy that caused the mux failure.
_PLEX_AC3_RETRY_AUDIO_ARGS = [
    "-a", "1,1",
    "-E", "fdk_aac,ac3",
    "-6", "stereo,5point1",
    "-B", "160,448",
]
_DVD_PLEX_PROFILE_NAME = "DVD Plex"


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


def _makemkv_pick_main_title(
    iso_path: str,
    runtime_minutes: int | None = None,
) -> tuple[int, int] | None:
    """
    Run 'makemkvcon -r info iso:<path>' and return (mkv_title_id, hb_title).

    mkv_title_id is the 0-based MakeMKV title index used with makemkvcon mkv.
    hb_title is the value to pass to HandBrake -t: TINFO attribute 24 (the
    source disc title number) if present, otherwise mkv_title_id + 1.

    MakeMKV filters and renumbers titles, so its index does not map simply to
    the disc's IFO title number.  Attribute 24 carries the original disc title
    number, which HandBrake uses (1-based).  Example: Super 8 TINFO:1,24,0,"24"
    means MakeMKV title 1 is disc title 24, so HandBrake needs -t 24.

    When runtime_minutes is provided, picks the title whose duration is
    closest to the runtime (allowing for PAL speed-up), ignoring titles
    under 50% of the runtime.  When runtime is unknown, picks the longest.

    Returns None if makemkvcon is unavailable or no titles are found.
    Never raises.
    """
    try:
        result = subprocess.run(
            ["makemkvcon", "-r", "info", f"iso:{iso_path}"],
            capture_output=True, text=True, timeout=_MKV_INFO_TIMEOUT,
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

    titles: dict[int, int] = {}          # mkv_title_id → duration_seconds
    disc_titles: dict[int, int] = {}     # mkv_title_id → source disc title (attr 24)

    for line in result.stdout.splitlines():
        m = _MKV_TINFO_DURATION_RE.match(line)
        if m:
            tid = int(m.group(1))
            secs = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4))
            titles[tid] = secs
            continue
        m = _MKV_TINFO_DISC_TITLE_RE.match(line)
        if m:
            disc_titles[int(m.group(1))] = int(m.group(2))

    if not titles:
        logger.warning("makemkvcon info: no titles found in %s", iso_path)
        return None

    mkv_title_id = _pick_main_title_by_runtime(titles, runtime_minutes)

    # Use attribute-24 disc title as the HandBrake -t value; fall back to
    # mkv_title_id + 1 (the naive 0-based → 1-based conversion) when absent.
    hb_title = disc_titles.get(mkv_title_id, mkv_title_id + 1)
    if mkv_title_id in disc_titles:
        logger.info(
            "_makemkv_pick_main_title: MakeMKV title %s → disc title %s (attr 24)",
            mkv_title_id, hb_title,
        )
    else:
        logger.info(
            "_makemkv_pick_main_title: MakeMKV title %s has no attr-24 → using %s (index+1)",
            mkv_title_id, hb_title,
        )

    return mkv_title_id, hb_title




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


def _encode_extract_handbrake_fallback(
    iso_path: str,
    output_path: str,
    tool_params: dict,
    hb_title: int,
    job_id: int,
    session_factory,
    runtime_minutes: int | None = None,
    mkv_log: str = "",
) -> bool:
    """HandBrake-direct fallback for when makemkvcon mkv extraction fails.

    hb_title is the value to pass to HandBrake -t: the source disc title
    number from TINFO attribute 24, or mkv_title_id + 1 when attribute 24
    is absent.  Both are determined by _makemkv_pick_main_title.

    --cfr regenerates timestamps from the source frame rate, making them
    strictly monotonic and preventing the backward-timestamp mux failures
    seen on discs with corrupt PTS runs (e.g. Chain Reaction disc 917).

    Runs the same duration sanity check as the normal path.
    Never raises.
    """
    logger.warning(
        "Encode job %s: MakeMKV extract failed — falling back to HandBrake "
        "directly from ISO %s",
        job_id, iso_path,
    )
    _update_job_progress(
        job_id, 0, "MakeMKV failed — HandBrake fallback", session_factory,
    )

    hb_command = [
        "HandBrakeCLI",
        "-i", iso_path,
        "-t", str(hb_title),
        "--no-dvdnav",
        "-o", output_path,
        "-f", "av_mkv",
        "-e", tool_params.get("encoder", "x264"),
        "-q", str(tool_params.get("quality", 18)),
        "--cfr",
        "--all-audio",
        "--aencoder", "copy",
        "--audio-copy-mask", "aac,ac3,eac3,truehd,dts,dtshd,mp3,flac",
        "--audio-fallback", "ac3",
        "--all-subtitles",
    ] + tool_params.get("extra_args", [])

    hb_result = _run_handbrake(
        hb_command, job_id, "HandBrake fallback from ISO", session_factory,
    )
    if not hb_result["success"]:
        combined_log = (
            "=== MakeMKV extraction ===\n" + mkv_log
            + "\n\n=== HandBrake fallback ===\n" + hb_result["log"]
        )
        _set_job_error(
            job_id, "HandBrake fallback from ISO failed",
            session_factory, log=combined_log,
        )
        return False

    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        _set_job_error(
            job_id, "Output missing or empty after HandBrake fallback",
            session_factory,
        )
        return False

    if not _check_output_duration(output_path, runtime_minutes, job_id, session_factory):
        return False

    logger.info(
        "HandBrake fallback complete: %s -> %s (%d bytes)",
        iso_path, output_path, os.path.getsize(output_path),
    )
    return True


def encode_extract_makemkv(
    iso_path: str,
    output_path: str,
    tool_params: dict,
    job_id: int,
    session_factory,
    runtime_minutes: int | None = None,
) -> bool:
    """
    Two-stage MakeMKV+HandBrake extraction with HandBrake-direct fallback.

    Stage 1: makemkvcon info selects the main title by runtime.
    Stage 2: makemkvcon mkv extracts to a temp MKV on the datastore.
    Stage 3: HandBrakeCLI re-encodes the temp MKV.

    If makemkvcon mkv fails (non-zero exit or no MKV produced) the function
    falls back to _encode_extract_handbrake_fallback, which encodes from the
    ISO directly using the MakeMKV-derived title number with --cfr.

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

    _update_job_progress(job_id, 0, "Scanning titles (MakeMKV)…", session_factory)
    pick = _makemkv_pick_main_title(iso_path, runtime_minutes=runtime_minutes)
    if pick is None:
        _set_job_error(
            job_id, "makemkvcon info failed: could not identify main title",
            session_factory,
        )
        return False
    mkv_title_id, hb_title = pick

    try:
        # Temp dir lives on the datastore so the extracted MKV (~4-8 GB) never
        # crosses filesystem boundaries before HandBrake reads it.
        with tempfile.TemporaryDirectory(dir=output_dir, prefix="discripper_mkv_") as tmp_dir:
            _update_job_progress(job_id, 0, "MakeMKV extract (stage 1/2)", session_factory)
            mkv_result = _run_makemkv_extract(iso_path, tmp_dir, mkv_title_id, job_id, session_factory)
            mkv_files = sorted(Path(tmp_dir).glob("*.mkv"))

            if not mkv_result["success"] or not mkv_files:
                # makemkvcon mkv failed or produced nothing — fall back to
                # HandBrake directly from the ISO with --cfr.
                return _encode_extract_handbrake_fallback(
                    iso_path, output_path, tool_params, hb_title,
                    job_id, session_factory,
                    runtime_minutes=runtime_minutes,
                    mkv_log=mkv_result["log"],
                )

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

    # Duration sanity check: if catalogue runtime is known, verify the output
    # length is within ±10% of runtime (or its PAL-adjusted equivalent).
    if not _check_output_duration(output_path, runtime_minutes, job_id, session_factory):
        return False

    logger.info(
        "MakeMKV+HandBrake extract complete: %s -> %s (%d bytes)",
        iso_path, output_path, os.path.getsize(output_path),
    )
    return True


# ---------------------------------------------------------------------------
# Post-encode checks
# ---------------------------------------------------------------------------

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


def _check_output_duration(
    output_path: str,
    runtime_minutes: int | None,
    job_id: int,
    session_factory,
) -> bool:
    """Verify ffprobe duration is within ±10% of runtime_minutes (or PAL version).

    Returns True if the check passes or cannot be performed.
    Returns False and marks the job error if duration is outside the window.
    """
    if runtime_minutes is None:
        return True
    actual_secs = _get_output_duration_seconds(output_path)
    if actual_secs is None:
        return True  # ffprobe unavailable or failed — accept
    runtime_secs = runtime_minutes * 60
    pal_secs = runtime_secs * _PAL_SPEED_FACTOR
    tolerance = runtime_secs * _DURATION_TOLERANCE
    if min(abs(actual_secs - runtime_secs), abs(actual_secs - pal_secs)) <= tolerance:
        return True
    actual_min = actual_secs / 60
    _set_job_error(
        job_id,
        f"duration {actual_min:.1f} min vs expected {runtime_minutes} min",
        session_factory,
    )
    return False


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
    runtime_minutes: int | None = None,
) -> bool:
    """Extract DVD main feature to MKV via MakeMKV+HandBrake two-stage pipeline.

    Always uses encode_extract_makemkv regardless of how the disc was ripped.
    HandBrake-from-ISO is not used because decoy-title discs (e.g. Super 8)
    fool HandBrake's scan into picking a fake title; makemkvcon info detects
    fakes and reports their real durations.

    Returns True on success, False on any failure.  Never raises.
    """
    return encode_extract_makemkv(
        iso_path, output_path, tool_params, job_id, session_factory,
        runtime_minutes=runtime_minutes,
    )


def encode_transcode(
    input_path: str,
    output_path: str,
    tool_params: dict,
    job_id: int,
    session_factory,
    profile_name: str = "",
) -> bool:
    """
    Transcodes input_path to output_path using a HandBrake preset.
    Used for both DVD Plex and DVD iPhone profiles.

    DVD Plex only: if HandBrake fails with an avformatMux /
    av_interleaved_write_frame error (corrupt AC3 passthrough packet), retries
    once with AC3 re-encoded at 5.1 / 448 kbps instead of copy:ac3.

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
        first_log = result["log"]

        # DVD Plex: if the mux failed due to a corrupt AC3 passthrough packet,
        # retry once with AC3 re-encoded instead of copy:ac3.
        if (
            profile_name == _DVD_PLEX_PROFILE_NAME
            and _HB_AVFORMAT_MUX_RE.search(first_log)
        ):
            logger.warning(
                "Encode job %s: MP4 mux failed — retrying with AC3 re-encoded "
                "instead of passthrough",
                job_id,
            )
            _update_job_progress(
                job_id, 0,
                "MP4 mux failed — retrying with AC3 re-encoded",
                session_factory,
            )
            # Remove any partial output before the retry.
            try:
                if os.path.exists(output_path):
                    os.remove(output_path)
            except Exception as exc:
                logger.warning(
                    "Encode job %s: could not remove partial output before retry: %s",
                    job_id, exc,
                )

            retry_cmd = command + _PLEX_AC3_RETRY_AUDIO_ARGS
            retry_result = _run_handbrake(
                retry_cmd, job_id, f"Transcoding — AC3 re-encode ({preset})", session_factory,
            )

            if not retry_result["success"]:
                _set_job_error(
                    job_id,
                    f"HandBrakeCLI failed (transcode + AC3 re-encode retry, preset: {preset!r})",
                    session_factory,
                    log=first_log + "\n\n--- AC3 re-encode retry ---\n\n" + retry_result["log"],
                )
                return False

            if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
                _set_job_error(
                    job_id,
                    "Output file missing or empty after AC3 re-encode retry",
                    session_factory,
                )
                return False

            logger.info(
                "DVD transcode (AC3 re-encode retry) complete: %s -> %s (%d bytes)",
                input_path, output_path, os.path.getsize(output_path),
            )
            return True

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
            runtime_minutes=disc_runtime_minutes,
        )
    else:
        success = encode_transcode(
            input_path, output_path, tool_params, job_id, session_factory,
            profile_name=profile_name,
        )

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
