"""
Diagnostic: compute device and ISO-equivalent DVD fingerprints for a disc.

Prints two fingerprints for the disc in the given drive:

  1. Device fingerprint — compute_dvd_id() on the device path, identical to
     what disc insertion records.

  2. ISO-equivalent fingerprint — same hash formula, but each IFO is trimmed
     to its self-reported logical byte count (from offset 0x1C of the IFO
     header) and zero-padded to the next 2048-byte boundary.  This matches
     what a dvdbackup+mkisofs ISO would hash to, because mkisofs packs each
     extracted IFO at its exact logical size, leaving only zero padding in the
     final sector.

If the two fingerprints differ it means DVDFileSize() returned more sectors for
at least one IFO than the IFO's own header claims — over-allocated UDF extents
on the physical disc.

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/fingerprint_disc.py --device /dev/srX
    DISCRIPPER_ENV=prod python3 scripts/fingerprint_disc.py --device /dev/srX --env prod
"""

import argparse
import ctypes
import hashlib
import os
import struct
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select, or_
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import Catalog, Disc, DiscType, Drive, JobStatus, RescueRun, RipJob
from ripper_service.disc_id import (
    DVD_READ_INFO_FILE,
    _REGION_BYTE_OFFSET,
    _VTS_COUNT_OFFSET,
    _lib,
    compute_dvd_id,
)


# ---------------------------------------------------------------------------
# ISO-equivalent fingerprint
# ---------------------------------------------------------------------------

def _ifo_logical_size(buf_raw: bytes, n_read: int) -> int:
    """
    Return the IFO's self-reported logical byte count.

    offset 0x1C in every IFO: last_sector_of_this_ifo (uint32 BE, 0-indexed).
    Logical size = (value + 1) * 2048.  Per DVD-Video spec this is always a
    multiple of 2048.  If the field is missing or zero, fall back to n_read.
    """
    if n_read < 0x20:
        return n_read
    last_sector = struct.unpack_from(">I", buf_raw, 0x1C)[0]
    if last_sector == 0:
        return n_read
    return (last_sector + 1) * 2048


def _hash_trimmed(buf_raw: bytes, n_read: int, logical_size: int) -> bytes:
    """
    Return the bytes to hash for one IFO using ISO-equivalent sizing.

    Trim to logical_size bytes; zero-pad to the next 2048-byte boundary.
    For spec-compliant IFOs (logical_size == n_read and both are multiples of
    2048) this is identical to buf_raw[:n_read].
    """
    use = min(logical_size, n_read)
    content = bytearray(buf_raw[:use])
    # Zero-pad to sector boundary (no-op when use is already a multiple of 2048)
    padded = ((use + 2047) // 2048) * 2048
    if len(content) < padded:
        content.extend(b"\x00" * (padded - len(content)))
    return bytes(content)


def compute_iso_equiv_fp(device_path: str) -> tuple[str | None, list[dict]]:
    """
    Compute the ISO-equivalent fingerprint using libdvdread.

    Returns (fingerprint_string | None, ifo_analysis_list).
    Each entry in ifo_analysis_list is a dict with keys:
      name, dvd_sectors, dvd_bytes, logical_bytes, diff_bytes
    """
    if _lib is None:
        return None, []

    dvd = _lib.DVDOpen(device_path.encode())
    if not dvd:
        return None, []

    analysis = []
    try:
        h = hashlib.md5()

        # --- VIDEO_TS.IFO ---
        f = _lib.DVDOpenFile(dvd, 0, DVD_READ_INFO_FILE)
        if not f:
            return None, analysis
        try:
            n_sectors = _lib.DVDFileSize(f)
            if n_sectors <= 0:
                return None, analysis
            buf = ctypes.create_string_buffer(n_sectors * 2048)
            n_read = _lib.DVDReadBytes(f, buf, n_sectors * 2048)
            if n_read <= 0:
                return None, analysis
            if n_read < _VTS_COUNT_OFFSET + 2:
                return None, analysis
            vts_count = struct.unpack_from(">H", buf.raw, _VTS_COUNT_OFFSET)[0]
            logical = _ifo_logical_size(buf.raw, n_read)
            analysis.append({
                "name": "VIDEO_TS.IFO",
                "dvd_sectors": n_sectors,
                "dvd_bytes": n_read,
                "logical_bytes": logical,
                "diff_bytes": n_read - logical,
            })
            content = bytearray(_hash_trimmed(buf.raw, n_read, logical))
            content[_REGION_BYTE_OFFSET] = 0x00
            h.update(bytes(content))
        finally:
            _lib.DVDCloseFile(f)

        # --- VTS_nn_0.IFO ---
        for i in range(1, vts_count + 1):
            f = _lib.DVDOpenFile(dvd, i, DVD_READ_INFO_FILE)
            if not f:
                continue
            try:
                n_sectors = _lib.DVDFileSize(f)
                if n_sectors <= 0:
                    continue
                buf = ctypes.create_string_buffer(n_sectors * 2048)
                n_read = _lib.DVDReadBytes(f, buf, n_sectors * 2048)
                if n_read <= 0:
                    continue
                logical = _ifo_logical_size(buf.raw, n_read)
                analysis.append({
                    "name": f"VTS_{i:02d}_0.IFO",
                    "dvd_sectors": n_sectors,
                    "dvd_bytes": n_read,
                    "logical_bytes": logical,
                    "diff_bytes": n_read - logical,
                })
                h.update(_hash_trimmed(buf.raw, n_read, logical))
            finally:
                _lib.DVDCloseFile(f)

        return f"ifo:{h.hexdigest()[:16]}", analysis

    finally:
        _lib.DVDClose(dvd)


# ---------------------------------------------------------------------------
# Active-rip/rescue check
# ---------------------------------------------------------------------------

def check_drive_busy(device_path: str, env: str, session) -> str | None:
    """
    Return a human-readable reason string if a rip or rescue is active on this
    drive, or None if the drive is idle.
    """
    drive = session.scalars(
        select(Drive)
        .where(Drive.device_path == device_path)
        .where(Drive.env == env)
    ).first()
    if drive is None:
        return None  # drive not in DB for this env — can't check, proceed

    # Active rip job on this drive
    active_rip = session.scalars(
        select(RipJob)
        .where(RipJob.drive_id == drive.id)
        .where(RipJob.status.in_([JobStatus.queued, JobStatus.running]))
    ).first()
    if active_rip:
        return (
            f"rip job #{active_rip.id} is {active_rip.status.value} on {device_path} "
            f"— refusing to open drive"
        )

    # Active rescue run for a disc on this drive
    active_rescue = session.scalars(
        select(RescueRun)
        .join(Disc, RescueRun.disc_id == Disc.id)
        .where(Disc.drive_id == drive.id)
        .where(RescueRun.status == "running")
    ).first()
    if active_rescue:
        return (
            f"rescue run #{active_rescue.id} is running for disc "
            f"#{active_rescue.disc_id} on {device_path} — refusing to open drive"
        )

    return None


# ---------------------------------------------------------------------------
# DB lookup
# ---------------------------------------------------------------------------

def lookup_fingerprints(fp_device: str | None, fp_iso: str | None, session) -> list[dict]:
    """
    Return a list of DB matches for either fingerprint.
    Each entry: {disc_id, title, imported, matched_by}.
    """
    fps = {}
    if fp_device:
        fps[fp_device] = "device"
    if fp_iso and fp_iso != fp_device:
        fps[fp_iso] = "ISO-equivalent"

    if not fps:
        return []

    rows = session.scalars(
        select(Disc).where(Disc.disc_fingerprint.in_(list(fps)))
    ).all()

    results = []
    for disc in rows:
        title = None
        if disc.catalog_id:
            cat = session.get(Catalog, disc.catalog_id)
            if cat:
                title = cat.title
        if not title:
            title = disc.temp_name or "(untitled)"
        results.append({
            "disc_id": disc.id,
            "title": title,
            "imported": disc.imported_filename is not None,
            "matched_by": fps.get(disc.disc_fingerprint, "?"),
            "stored_fp": disc.disc_fingerprint,
        })

    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Diagnostic: compute device and ISO-equivalent DVD fingerprints."
    )
    parser.add_argument("--device", required=True, metavar="PATH",
                        help="Optical drive device path, e.g. /dev/sr0")
    parser.add_argument("--env", default=os.environ.get("DISCRIPPER_ENV", "dev"),
                        choices=["dev", "prod"],
                        help="Database environment to query (default: $DISCRIPPER_ENV or dev)")
    args = parser.parse_args()

    device = args.device
    env = args.env

    if _lib is None:
        print("ERROR: libdvdread not available — cannot compute fingerprints.", file=sys.stderr)
        sys.exit(1)

    # --- DB connection (read-only operations only) ---
    cfg = load_config(env)
    db_url = get_db_url(cfg)
    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        # --- Refuse if a rip or rescue is running on this drive ---
        reason = check_drive_busy(device, env, session)
        if reason:
            print(f"REFUSED: {reason}", file=sys.stderr)
            sys.exit(1)

        # --- Compute device fingerprint (standard path) ---
        print(f"Opening {device} via libdvdread…")
        fp_device = compute_dvd_id(device)

        # --- Compute ISO-equivalent fingerprint ---
        fp_iso_equiv, analysis = compute_iso_equiv_fp(device)

        # --- Print IFO size analysis ---
        print()
        print("IFO size analysis:")
        any_diff = False
        for entry in analysis:
            diff = entry["diff_bytes"]
            tag = ""
            if diff > 0:
                tag = f"  ← OVER-ALLOCATED by {diff // 2048} sector(s) ({diff} bytes)"
                any_diff = True
            elif diff < 0:
                tag = f"  ← UNDER (unexpected: {diff} bytes)"
            print(
                f"  {entry['name']:20s}  DVDFileSize={entry['dvd_sectors']} sectors "
                f"({entry['dvd_bytes']} bytes)  logical={entry['logical_bytes']} bytes{tag}"
            )
        if not analysis:
            print("  (no IFO data — libdvdread read failed)")

        # --- Print fingerprints ---
        print()
        print(f"Device fingerprint:         {fp_device or '(failed)'}")
        print(f"ISO-equivalent fingerprint: {fp_iso_equiv or '(failed)'}")
        print()
        if fp_device and fp_iso_equiv:
            if fp_device == fp_iso_equiv:
                print("Device FP == ISO-equiv FP: YES  (all IFO sizes are spec-compliant)")
            else:
                print("Device FP == ISO-equiv FP: NO   (IFO UDF extent > logical size on physical disc)")
        elif not any_diff:
            print("Device FP == ISO-equiv FP: YES  (no over-allocation detected)")

        # --- DB lookup ---
        print()
        print(f"Database lookup (env: {env}):")
        matches = lookup_fingerprints(fp_device, fp_iso_equiv, session)
        if not matches:
            print("  No matching discs found.")
        else:
            for m in matches:
                imp = "imported" if m["imported"] else "ripped"
                print(
                    f"  disc #{m['disc_id']:5d}  {m['title']:<40s}  {imp:<8s}  "
                    f"matched by: {m['matched_by']}"
                )

    finally:
        session.close()
        engine.dispose()


if __name__ == "__main__":
    main()
