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

Algorithm
---------
Single sequential pass, LBA 0 → N-1:
  • At each VOB extent's start LBA: dvdcss_seek(KEY) to negotiate CSS title key.
  • Within VOB extents: dvdcss_read(DECRYPT) in _BATCH_SECTORS-sector chunks.
  • Between / after VOB extents: direct read from the input file in _PLAIN_CHUNK
    chunks (fast — no dvdcss overhead for non-scrambled data).
  • Overlapping extents (same physical sectors, multiple directory entries) are
    merged into one pass; each unique start LBA triggers one key negotiation.

Output is written to <output_path>.tmp then renamed on success; the input file
is never modified.  The caller chooses the output location (usually the rescue
disk, not the datastore, to avoid NFS random-write overhead).
"""

import ctypes
import ctypes.util
import re
import shutil
import struct
import time
from pathlib import Path

SECTOR_SIZE = 2048
DVDCSS_SEEK_KEY = 1
DVDCSS_READ_DECRYPT = 1
_BATCH_SECTORS = 128                 # sectors per dvdcss_read call (256 KB)
_PLAIN_CHUNK   = 32 * 1024 * 1024   # bytes per plain-read chunk (32 MB)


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
# Free-space check
# ---------------------------------------------------------------------------

def _check_free_space(directory: Path, needed: int) -> tuple:
    """Return (free_bytes, ok).  ok=True when free >= needed."""
    try:
        usage = shutil.disk_usage(directory)
        return usage.free, usage.free >= needed
    except OSError:
        return 0, True   # can't determine → proceed optimistically


# ---------------------------------------------------------------------------
# Progress helper
# ---------------------------------------------------------------------------

def _progress_line(done: int, total: int, t0: float, label: str) -> str:
    pct = done * 100 // total if total > 0 else 100
    pct5 = (pct // 5) * 5
    elapsed = time.monotonic() - t0
    mbps = (done / 1_048_576) / elapsed if elapsed > 0.1 else 0.0
    rem_bytes = total - done
    if mbps > 0:
        eta_s = int(rem_bytes / (mbps * 1_048_576))
        eta_m, eta_s = divmod(eta_s, 60)
        eta_str = f"{eta_m}:{eta_s:02d}"
    else:
        eta_str = "--:--"
    done_mb = done / 1_048_576
    total_mb = total / 1_048_576
    return (
        f"  {label}: {pct5}%  "
        f"{done_mb:.0f}/{total_mb:.0f} MB  "
        f"{mbps:.1f} MB/s  ETA {eta_str}"
    )


# ---------------------------------------------------------------------------
# Main decrypt function — single sequential pass
# ---------------------------------------------------------------------------

def decrypt_dvd_image(
    image_path: Path,
    output_path: Path,
    *,
    log_fn=None,
    cancelled=None,
) -> None:
    """Single-pass sequential CSS decrypt of image_path to output_path.

    Writes to <output_path>.tmp then atomically renames on success.
    The output is on the same filesystem as output_path (choose the rescue
    disk rather than NFS to avoid random-write overhead).

    Before starting, verifies that output_path's filesystem has at least
    image_size bytes free; raises RuntimeError if not.

    Raises DecryptCancelled if cancelled event is set.
    Raises RuntimeError / OSError on failure (tmp is deleted before raising).

    log_fn: callable(str) for progress lines; defaults to print.
    cancelled: threading.Event; checked every batch.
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

    _log(f"  Image: {img_size / 1_073_741_824:.2f} GB  ({total_sectors:,} sectors)")

    # Free-space check on the destination filesystem (rescue disk)
    free, ok = _check_free_space(output_path.parent, img_size)
    if not ok:
        raise RuntimeError(
            f"Not enough free space in {output_path.parent}: "
            f"need {img_size // 1_048_576:,} MB, "
            f"have {free // 1_048_576:,} MB free"
        )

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

    # Build merged non-overlapping VOB coverage (sorted by start LBA)
    merged = []   # list of [start, end]
    for _, lba, count in sorted(vobs, key=lambda x: x[1]):
        end = lba + count
        if merged and merged[-1][1] >= lba:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([lba, end])

    # Set of LBAs where DVDCSS_SEEK_KEY must be called (each VOB's start)
    vob_key_set = {lba for _, lba, _ in vobs}
    vob_key_list = sorted(vob_key_set)

    _log("  Loading libdvdcss…")
    lib = load_libdvdcss()

    handle = lib.dvdcss_open(str(image_path).encode())
    if not handle:
        raise RuntimeError("dvdcss_open failed — image may not be CSS-encrypted")

    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.unlink(missing_ok=True)

    try:
        buf = ctypes.create_string_buffer(SECTOR_SIZE * _BATCH_SECTORS)
        t0 = time.monotonic()
        bytes_written = 0
        last_pct5 = -1

        def _maybe_progress() -> None:
            nonlocal last_pct5
            if img_size <= 0:
                return
            pct = bytes_written * 100 // img_size
            pct5 = (pct // 5) * 5
            if pct5 > last_pct5:
                _log(_progress_line(bytes_written, img_size, t0, "decrypt"))
                last_pct5 = pct5

        with open(image_path, "rb") as f_in, open(tmp_path, "wb") as f_out:
            pos = 0           # current LBA position in the sequential walk
            m_idx = 0         # pointer into merged[] list
            k_idx = 0         # pointer into vob_key_list

            while pos < total_sectors:
                _check()

                # Advance merged pointer past fully-written intervals
                while m_idx < len(merged) and merged[m_idx][1] <= pos:
                    m_idx += 1

                if m_idx < len(merged) and merged[m_idx][0] <= pos:
                    # ---- VOB region ----------------------------------------
                    int_end = merged[m_idx][1]

                    # Key negotiation at VOB start LBAs
                    if pos in vob_key_set:
                        rc = lib.dvdcss_seek(handle, pos, DVDCSS_SEEK_KEY)
                        if rc < 0:
                            raise RuntimeError(
                                f"dvdcss_seek KEY failed at LBA {pos}"
                            )

                    # Advance key pointer to first key > pos
                    while k_idx < len(vob_key_list) and vob_key_list[k_idx] <= pos:
                        k_idx += 1
                    next_key = (vob_key_list[k_idx]
                                if k_idx < len(vob_key_list) else total_sectors)
                    # Read up to: next key boundary OR end of this interval
                    decrypt_end = min(int_end, next_key)

                    # Decrypt in _BATCH_SECTORS chunks
                    while pos < decrypt_end:
                        _check()
                        batch = min(_BATCH_SECTORS, decrypt_end - pos)
                        n = lib.dvdcss_read(handle, buf, batch, DVDCSS_READ_DECRYPT)
                        if n <= 0:
                            raise RuntimeError(
                                f"dvdcss_read failed at LBA {pos} (rc={n})"
                            )
                        f_out.write(buf.raw[: n * SECTOR_SIZE])
                        pos += n
                        bytes_written += n * SECTOR_SIZE
                        _maybe_progress()

                else:
                    # ---- Non-VOB region (IFOs, BUPs, padding) --------------
                    if m_idx < len(merged):
                        region_end = merged[m_idx][0]
                    else:
                        region_end = total_sectors

                    to_copy = (region_end - pos) * SECTOR_SIZE
                    f_in.seek(pos * SECTOR_SIZE)
                    while to_copy > 0:
                        _check()
                        chunk = min(_PLAIN_CHUNK, to_copy)
                        data = f_in.read(chunk)
                        if not data:
                            break
                        f_out.write(data)
                        n_sectors = len(data) // SECTOR_SIZE
                        pos += n_sectors
                        bytes_written += len(data)
                        to_copy -= len(data)
                        _maybe_progress()

        # Emit 100% if we didn't already
        if last_pct5 < 100:
            _log(_progress_line(img_size, img_size, t0, "decrypt"))

        elapsed = time.monotonic() - t0
        avg_mbps = (img_size / 1_048_576) / elapsed if elapsed > 0 else 0
        _log(f"  Decrypt done in {elapsed:.0f}s  ({avg_mbps:.1f} MB/s avg)")

        if output_path.exists():
            output_path.unlink()
        tmp_path.rename(output_path)
        _log(f"  Output: {output_path.stat().st_size / 1_073_741_824:.2f} GB")

    except DecryptCancelled:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        lib.dvdcss_close(handle)
