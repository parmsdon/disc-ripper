"""DVD CSS decryption via libdvdcss.

Shared by scripts/decrypt_dvd_image.py (manual CLI) and
ripper_service/rescue_worker.py (Make ISO & Replace primary path).

Public API
----------
find_vob_extents(image_path) -> list[(name, lba, sector_count)]
load_libdvdcss()             -> ctypes.CDLL
decrypt_dvd_image(image_path, output_path, *, log_fn, cancelled)

Raises
------
DecryptCancelled — cancelled event was set during decryption
RuntimeError     — library not found, dvdcss_open failed, or I/O error
"""

import ctypes
import ctypes.util
import re
import shutil
import struct
import threading
import time
from pathlib import Path

SECTOR_SIZE = 2048
DVDCSS_SEEK_KEY = 1
DVDCSS_READ_DECRYPT = 1
_BATCH_SECTORS = 128   # read 256 KB per dvdcss_read call


class DecryptCancelled(Exception):
    """Raised when the caller's cancelled Event is set during decryption."""


# ---------------------------------------------------------------------------
# libdvdcss loader
# ---------------------------------------------------------------------------

def load_libdvdcss() -> ctypes.CDLL:
    """Load libdvdcss.  Raises RuntimeError if not found."""
    for name in ("libdvdcss.so.2", "libdvdcss.so.1", "libdvdcss.so", "dvdcss"):
        path = ctypes.util.find_library(name)
        if path:
            try:
                lib = ctypes.cdll.LoadLibrary(path)
                _setup_dvdcss(lib)
                return lib
            except OSError:
                pass
    for path in (
        "/usr/lib64/libdvdcss.so.2",
        "/usr/lib/libdvdcss.so.2",
        "/usr/local/lib/libdvdcss.so.2",
        "/usr/local/lib64/libdvdcss.so.2",
    ):
        try:
            lib = ctypes.cdll.LoadLibrary(path)
            _setup_dvdcss(lib)
            return lib
        except OSError:
            pass
    raise RuntimeError(
        "libdvdcss not found — install libdvdcss2 (Fedora: libdvdcss-devel)"
    )


def _setup_dvdcss(lib: ctypes.CDLL) -> None:
    lib.dvdcss_open.restype  = ctypes.c_void_p
    lib.dvdcss_open.argtypes = [ctypes.c_char_p]
    lib.dvdcss_seek.restype  = ctypes.c_int
    lib.dvdcss_seek.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.dvdcss_read.restype  = ctypes.c_int
    lib.dvdcss_read.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ]
    lib.dvdcss_close.restype  = ctypes.c_int
    lib.dvdcss_close.argtypes = [ctypes.c_void_p]


# ---------------------------------------------------------------------------
# ISO 9660 filesystem parser
# ---------------------------------------------------------------------------

def _read_dir_records(data: bytes) -> list:
    """Parse ISO 9660 directory records.  Returns [(name, lba, size, is_dir)].
    Skips dot/dotdot entries (identity bytes 0x00 and 0x01).
    """
    records = []
    pos = 0
    while pos < len(data):
        rec_len = data[pos]
        if rec_len == 0:
            next_bound = ((pos // SECTOR_SIZE) + 1) * SECTOR_SIZE
            if next_bound >= len(data):
                break
            pos = next_bound
            continue
        if pos + rec_len > len(data):
            break
        flags    = data[pos + 25]
        lba      = struct.unpack_from("<I", data, pos + 2)[0]
        size     = struct.unpack_from("<I", data, pos + 10)[0]
        id_len   = data[pos + 32]
        raw_name = data[pos + 33 : pos + 33 + id_len]
        if raw_name in (b"\x00", b"\x01"):
            pos += rec_len
            continue
        name = raw_name.decode("ascii", errors="replace").split(";")[0]
        records.append((name, lba, size, bool(flags & 0x02)))
        pos += rec_len
    return records


def find_vob_extents(image_path: Path) -> list:
    """Parse ISO 9660 to find all VOB files in VIDEO_TS/.

    Returns list of (name: str, lba: int, sector_count: int) sorted by LBA.
    Raises ValueError for non-ISO-9660 images or missing VIDEO_TS directory.
    """
    with open(image_path, "rb") as f:
        f.seek(16 * SECTOR_SIZE)
        pvd = f.read(SECTOR_SIZE)

    if len(pvd) < 190 or pvd[0:1] != b"\x01" or pvd[1:6] != b"CD001":
        raise ValueError(f"Not a valid ISO 9660 image: {image_path}")

    root_lba  = struct.unpack_from("<I", pvd, 158)[0]
    root_size = struct.unpack_from("<I", pvd, 166)[0]

    with open(image_path, "rb") as f:
        f.seek(root_lba * SECTOR_SIZE)
        root_data = f.read(root_size)

    vts_lba = vts_size = None
    for name, lba, size, is_dir in _read_dir_records(root_data):
        if is_dir and name.upper() == "VIDEO_TS":
            vts_lba, vts_size = lba, size
            break
    if vts_lba is None:
        raise ValueError("VIDEO_TS directory not found in image")

    with open(image_path, "rb") as f:
        f.seek(vts_lba * SECTOR_SIZE)
        vts_data = f.read(vts_size)

    vobs = []
    for name, lba, size, is_dir in _read_dir_records(vts_data):
        if not is_dir and name.upper().endswith(".VOB"):
            sector_count = max(1, (size + SECTOR_SIZE - 1) // SECTOR_SIZE)
            vobs.append((name, lba, sector_count))

    if not vobs:
        raise ValueError("No VOB files found in VIDEO_TS/")

    vobs.sort(key=lambda x: x[1])
    return vobs


def _vts_sort_key(name: str) -> tuple:
    """Return (vts_number, file_index) for processing order."""
    m = re.match(r"VTS_(\d+)_(\d+)\.VOB$", name, re.IGNORECASE)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    return (0, 0)   # VIDEO_TS.VOB first


# ---------------------------------------------------------------------------
# Main decrypt function
# ---------------------------------------------------------------------------

def decrypt_dvd_image(
    image_path: Path,
    output_path: Path,
    *,
    log_fn=None,
    cancelled=None,
) -> None:
    """Decrypt CSS-scrambled sectors in image_path, writing to output_path.

    Writes to <output_path>.tmp then atomically renames on success.
    Raises DecryptCancelled if cancelled event is set.
    Raises RuntimeError / OSError on failure (tmp is deleted before raising).

    log_fn: callable(str) for progress lines; defaults to print.
    cancelled: threading.Event; checked every batch and between VOBs.
    """
    if log_fn is None:
        log_fn = print

    def _log(msg: str) -> None:
        log_fn(msg)

    def _check() -> None:
        if cancelled and cancelled.is_set():
            raise DecryptCancelled("Decryption cancelled")

    img_size = image_path.stat().st_size
    total_sectors = img_size // SECTOR_SIZE
    if img_size % SECTOR_SIZE != 0:
        _log(f"  Warning: image size {img_size} not a sector multiple")

    _log(f"  Image: {img_size / 1024**3:.2f} GB  ({total_sectors:,} sectors)")

    _log("  Parsing ISO 9660 filesystem…")
    vobs = find_vob_extents(image_path)
    total_vob_sectors = sum(c for _, _, c in vobs)
    unique_vob_sectors = len(
        {s for _, lba, count in vobs for s in range(lba, lba + count)}
    )

    _log(f"  Found {len(vobs)} VOB file(s):")
    for name, lba, count in vobs:
        _log(f"    {name:30s}  LBA {lba:7d}  {count:7,} sectors")
    if total_vob_sectors != unique_vob_sectors:
        overlap = total_vob_sectors - unique_vob_sectors
        _log(f"  Overlapping extents: {overlap:,} duplicate sector(s) — will decrypt once")

    _check()

    _log("  Loading libdvdcss…")
    lib = load_libdvdcss()

    handle = lib.dvdcss_open(str(image_path).encode())
    if not handle:
        raise RuntimeError(
            "dvdcss_open failed — image may not be CSS-encrypted"
        )

    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.unlink(missing_ok=True)

    try:
        # Phase 1: copy entire image to tmp, preserving zero-filled unreadable sectors
        _log(f"  Phase 1/2: copying image → {tmp_path.name}…")
        _copy_image(image_path, tmp_path, img_size, _log, _check)

        # Phase 2: decrypt VOB sectors in-place in tmp
        # dvdcss reads from the original encrypted image; we write to tmp.
        _log("  Phase 2/2: decrypting VOB sectors…")
        decrypted: set = set()
        buf = ctypes.create_string_buffer(SECTOR_SIZE * _BATCH_SECTORS)
        ordered_vobs = sorted(vobs, key=lambda x: _vts_sort_key(x[0]))
        last_progress = time.monotonic()

        with open(tmp_path, "r+b") as out_f:
            for name, lba, count in ordered_vobs:
                _check()
                new_count = sum(1 for s in range(lba, lba + count)
                                if s not in decrypted)
                if new_count == 0:
                    _log(f"    {name}: all {count} sectors already decrypted — skip")
                    continue

                _log(f"    {name}: {new_count:,} new sector(s)  LBA {lba}–{lba + count - 1}")

                rc = lib.dvdcss_seek(handle, lba, DVDCSS_SEEK_KEY)
                if rc < 0:
                    _log(f"    Warning: dvdcss_seek failed for {name} — skipping")
                    continue
                dvd_pos = rc

                pos = lba
                while pos < lba + count:
                    _check()
                    if dvd_pos != pos:
                        rc2 = lib.dvdcss_seek(handle, pos, 0)
                        if rc2 >= 0:
                            dvd_pos = rc2

                    batch = min(_BATCH_SECTORS, lba + count - pos)
                    n = lib.dvdcss_read(handle, buf, batch, DVDCSS_READ_DECRYPT)
                    if n <= 0:
                        _log(f"    Warning: read failed at sector {pos} (n={n})")
                        pos += max(1, batch)
                        dvd_pos = pos
                        continue

                    for i in range(n):
                        sector = pos + i
                        if sector not in decrypted:
                            out_f.seek(sector * SECTOR_SIZE)
                            out_f.write(
                                buf.raw[i * SECTOR_SIZE : (i + 1) * SECTOR_SIZE]
                            )
                            decrypted.add(sector)

                    pos += n
                    dvd_pos += n

                    now = time.monotonic()
                    if unique_vob_sectors > 0 and now - last_progress >= 10.0:
                        done = len(decrypted)
                        pct  = done * 100 // unique_vob_sectors
                        _log(f"  Progress: {done:,}/{unique_vob_sectors:,} ({pct}%)")
                        last_progress = now

        _log(f"  Decrypted {len(decrypted):,} unique VOB sectors.")

        if output_path.exists():
            output_path.unlink()
        tmp_path.rename(output_path)
        _log(f"  Output: {output_path.stat().st_size / 1024**3:.2f} GB")

    except DecryptCancelled:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        lib.dvdcss_close(handle)


def _copy_image(
    src: Path, dst: Path, total_size: int, log_fn, check_fn
) -> None:
    """Copy src → dst in 32 MiB chunks, calling log_fn for progress."""
    chunk_bytes = 32 * 1024 * 1024
    copied = 0
    last_pct = -1
    with open(src, "rb") as s, open(dst, "wb") as d:
        while True:
            check_fn()
            data = s.read(chunk_bytes)
            if not data:
                break
            d.write(data)
            copied += len(data)
            if total_size > 0:
                pct = copied * 100 // total_size
                if pct != last_pct and pct % 10 == 0:
                    log_fn(
                        f"  Copy: {copied / 1024**3:.1f} / "
                        f"{total_size / 1024**3:.1f} GB ({pct}%)"
                    )
                    last_pct = pct
