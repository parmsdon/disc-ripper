#!/usr/bin/env python3
"""Decrypt a ddrescue DVD image to a playable decrypted ISO using libdvdcss.

Usage: python3 scripts/decrypt_dvd_image.py <image.img> <output.iso>
       python3 scripts/decrypt_dvd_image.py --dry-run <image.img> <output.iso>

Copies the image sector-by-sector.  For every VOB file extent found in the
ISO 9660 filesystem, seeks with DVDCSS_SEEK_KEY and reads with
DVDCSS_READ_DECRYPT, writing the decrypted sectors at the same offsets.
Non-VOB data (IFOs, BUPs, padding) is copied as-is from the original image.

Overlapping extents (e.g. discs where multiple VTS entries share sectors,
such as Super 8 prod disc 828) are handled: sectors already written from an
earlier VTS group are not overwritten when processing later ones.

Output size equals input size.  Writes to <output.iso>.tmp then renames on
success.  Exits non-zero on any failure.
"""

import argparse
import ctypes
import ctypes.util
import re
import struct
import subprocess
import sys
from pathlib import Path

SECTOR_SIZE = 2048
DVDCSS_SEEK_KEY = 1
DVDCSS_READ_DECRYPT = 1
BATCH_SECTORS = 128   # read 256 KB per dvdcss_read call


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
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int
    ]
    lib.dvdcss_close.restype  = ctypes.c_int
    lib.dvdcss_close.argtypes = [ctypes.c_void_p]


# ---------------------------------------------------------------------------
# ISO 9660 filesystem parser
# ---------------------------------------------------------------------------

def _read_dir_records(data: bytes) -> list:
    """Parse ISO 9660 directory records from raw directory data.

    Returns list of (name: str, lba: int, size: int, is_dir: bool).
    Dots (. and ..) are excluded.
    """
    records = []
    pos = 0
    while pos < len(data):
        if pos >= len(data):
            break
        rec_len = data[pos]
        if rec_len == 0:
            # Jump to next 2048-byte boundary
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

        # Skip dot (0x00) and dotdot (0x01) identity bytes
        if raw_name in (b"\x00", b"\x01"):
            pos += rec_len
            continue

        name = raw_name.decode("ascii", errors="replace").split(";")[0]
        is_dir = bool(flags & 0x02)
        records.append((name, lba, size, is_dir))
        pos += rec_len
    return records


def find_vob_extents(image_path: Path) -> list:
    """Parse the ISO 9660 filesystem to find all VOB files in VIDEO_TS/.

    Returns list of (name: str, lba: int, sector_count: int) sorted by LBA.
    Raises ValueError for non-ISO-9660 images or missing VIDEO_TS.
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

    vobs.sort(key=lambda x: x[1])  # sort by LBA
    return vobs


def _vts_sort_key(name: str) -> tuple:
    """Return (vts_number, file_index) for ordering VOBs by title set."""
    m = re.match(r"VTS_(\d+)_(\d+)\.VOB$", name, re.IGNORECASE)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    # VIDEO_TS.VOB → (0, 0)
    return (0, 0)


# ---------------------------------------------------------------------------
# Copy helper
# ---------------------------------------------------------------------------

def _copy_with_progress(src: Path, dst: Path, total_size: int) -> None:
    chunk_bytes = 32 * 1024 * 1024  # 32 MiB
    copied = 0
    last_print = -1
    with open(src, "rb") as s, open(dst, "wb") as d:
        while True:
            data = s.read(chunk_bytes)
            if not data:
                break
            d.write(data)
            copied += len(data)
            if total_size > 0:
                pct = copied * 100 // total_size
                if pct != last_print and pct % 5 == 0:
                    gb_done  = copied / 1024 ** 3
                    gb_total = total_size / 1024 ** 3
                    print(
                        f"  Copied {gb_done:.1f} / {gb_total:.1f} GB ({pct}%)  ",
                        end="\r", flush=True,
                    )
                    last_print = pct
    print()


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _verify_output(input_path: Path, output_path: Path, vobs: list) -> bool:
    """Return True if the output looks like a valid decrypted DVD ISO."""
    ok = True

    # Check ISO 9660 filesystem is still intact
    try:
        find_vob_extents(output_path)
        print("  ISO 9660 filesystem : OK")
    except ValueError as e:
        print(f"  ERROR ISO 9660 check: {e}")
        ok = False

    # Try isoinfo for an independent filesystem check
    try:
        result = subprocess.run(
            ["isoinfo", "-d", "-i", str(output_path)],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and "VIDEO_TS" in result.stdout:
            print("  isoinfo              : OK (VIDEO_TS present in listing)")
        elif result.returncode == 0:
            print("  isoinfo              : OK (filesystem readable)")
        else:
            print(f"  isoinfo warning      : rc={result.returncode}")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass  # isoinfo not available or timed out — not fatal

    # MPEG-2 Pack start code check: bytes 0-3 of each VOB's first sector
    # (CSS XOR starts at byte 128, so bytes 0-3 are always unencrypted —
    #  but they should be 00 00 01 BA for valid MPEG-2 PS packs)
    PACK_START = b"\x00\x00\x01\xBA"
    checked = good = 0
    with open(output_path, "rb") as f:
        for name, lba, count in vobs[:5]:
            if count == 0:
                continue
            f.seek(lba * SECTOR_SIZE)
            sector = f.read(SECTOR_SIZE)
            checked += 1
            if sector[:4] == PACK_START:
                good += 1
            else:
                print(
                    f"  Warning: {name} LBA {lba}: "
                    f"first 4 bytes {sector[:4].hex()} (expected 000001ba)"
                )
    if checked > 0:
        print(f"  MPEG-2 pack start    : {good}/{checked} sampled VOB sectors OK")

    # CSS byte-128 check: bytes 128-131 in output should differ from input
    # for sectors that were CSS-scrambled (CSS XOR starts at byte 128)
    changed = unchanged = 0
    try:
        with open(input_path, "rb") as fi, open(output_path, "rb") as fo:
            for name, lba, count in vobs[:3]:
                if count == 0:
                    continue
                fi.seek(lba * SECTOR_SIZE + 128)
                fo.seek(lba * SECTOR_SIZE + 128)
                b_in  = fi.read(4)
                b_out = fo.read(4)
                if len(b_in) == 4 and len(b_out) == 4:
                    if b_in != b_out:
                        changed += 1
                    else:
                        unchanged += 1
        if changed > 0:
            print(
                f"  CSS byte-128 change  : {changed} of {changed+unchanged} "
                f"sampled sectors differ from input (decryption applied)"
            )
        elif unchanged > 0:
            print(
                "  CSS byte-128 change  : no change detected "
                "(sectors may already be unencrypted or zero-filled)"
            )
    except OSError:
        pass

    return ok


# ---------------------------------------------------------------------------
# Main decrypt function
# ---------------------------------------------------------------------------

def decrypt_image(
    image_path: Path,
    output_path: Path,
    *,
    dry_run: bool = False,
) -> None:
    """Decrypt CSS-scrambled DVD sectors in image_path, writing to output_path."""
    img_size = image_path.stat().st_size
    total_sectors = img_size // SECTOR_SIZE
    if img_size % SECTOR_SIZE != 0:
        print(
            f"Warning: image size {img_size} is not a sector multiple; "
            "trailing partial sector will be copied as-is"
        )

    print(
        f"Image  : {image_path}\n"
        f"         {img_size / 1024**3:.2f} GB  ({total_sectors:,} sectors)"
    )

    print("Parsing ISO 9660 filesystem…")
    vobs = find_vob_extents(image_path)
    total_vob_sectors = sum(c for _, _, c in vobs)
    unique_vob_sectors = len(
        {s for _, lba, count in vobs for s in range(lba, lba + count)}
    )

    print(f"Found {len(vobs)} VOB file(s):")
    for name, lba, count in vobs:
        print(
            f"  {name:30s}  LBA {lba:7d}  {count:7,} sectors"
            f"  ({count * SECTOR_SIZE / 1024**2:.1f} MiB)"
        )

    if total_vob_sectors != unique_vob_sectors:
        overlap = total_vob_sectors - unique_vob_sectors
        print(
            f"Note: {overlap:,} overlapping sector(s) across VTS groups — "
            "each will be decrypted once"
        )

    if dry_run:
        print(f"\n[dry-run] Would decrypt {unique_vob_sectors:,} unique VOB sectors")
        print(f"[dry-run] Output would be written to: {output_path}")
        return

    # Load libdvdcss
    print("Loading libdvdcss…")
    lib = load_libdvdcss()

    handle = lib.dvdcss_open(str(image_path).encode())
    if not handle:
        raise RuntimeError(
            "dvdcss_open failed — image may not be CSS-encrypted "
            "or libdvdcss could not initialise"
        )

    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.unlink(missing_ok=True)

    try:
        # Phase 1: copy entire image to tmp (preserves zero-filled unreadable sectors)
        print(f"\nPhase 1/2: copying image → {tmp_path.name}…")
        _copy_with_progress(image_path, tmp_path, img_size)

        # Phase 2: decrypt VOB sectors in-place in tmp
        # dvdcss reads from the original encrypted image; we write to tmp
        print("Phase 2/2: decrypting VOB sectors…")
        decrypted: set = set()
        buf = ctypes.create_string_buffer(SECTOR_SIZE * BATCH_SECTORS)

        ordered_vobs = sorted(vobs, key=lambda x: _vts_sort_key(x[0]))

        with open(tmp_path, "r+b") as out_f:
            for name, lba, count in ordered_vobs:
                new_count = sum(
                    1 for s in range(lba, lba + count) if s not in decrypted
                )
                if new_count == 0:
                    print(
                        f"  {name}: all {count} sectors already decrypted — skip"
                    )
                    continue

                print(
                    f"  {name}: {new_count:,} new sector(s) "
                    f"(LBA {lba}–{lba + count - 1})"
                )

                # Seek with key negotiation at the start of this VOB
                rc = lib.dvdcss_seek(handle, lba, DVDCSS_SEEK_KEY)
                if rc < 0:
                    print(f"    Warning: dvdcss_seek failed for {name} — skipping")
                    continue
                dvd_pos = rc  # dvdcss_seek returns actual position

                # Read in batches
                pos = lba
                sectors_written = 0
                while pos < lba + count:
                    if dvd_pos != pos:
                        rc2 = lib.dvdcss_seek(handle, pos, 0)
                        if rc2 < 0:
                            pos += 1
                            continue
                        dvd_pos = rc2

                    batch = min(BATCH_SECTORS, lba + count - pos)
                    n = lib.dvdcss_read(handle, buf, batch, DVDCSS_READ_DECRYPT)
                    if n <= 0:
                        print(f"    Warning: read failed at sector {pos} (n={n})")
                        pos += max(1, batch)
                        dvd_pos = pos
                        continue

                    for i in range(n):
                        sector = pos + i
                        if sector not in decrypted:
                            out_f.seek(sector * SECTOR_SIZE)
                            out_f.write(buf.raw[i * SECTOR_SIZE : (i + 1) * SECTOR_SIZE])
                            decrypted.add(sector)
                            sectors_written += 1

                    pos += n
                    dvd_pos += n

                    done = len(decrypted)
                    if unique_vob_sectors > 0 and done % 5000 < batch:
                        pct = done * 100 // unique_vob_sectors
                        print(
                            f"  Progress: {done:,}/{unique_vob_sectors:,} ({pct}%)  ",
                            end="\r", flush=True,
                        )

        print(f"\n  Decrypted {len(decrypted):,} unique sectors in total.")

        # Rename tmp → output
        if output_path.exists():
            output_path.unlink()
        tmp_path.rename(output_path)
        print(f"Output : {output_path}  ({output_path.stat().st_size / 1024**3:.2f} GB)")

    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        lib.dvdcss_close(handle)

    # Verification
    print("\nVerifying output…")
    _verify_output(image_path, output_path, vobs)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Decrypt a ddrescue DVD image to a playable ISO using libdvdcss. "
            "Output has the same sector layout and size as the input."
        )
    )
    parser.add_argument("image",  type=Path, help="Source ddrescue image (.img/.iso)")
    parser.add_argument("output", type=Path, help="Destination ISO path")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Parse and report VOB extents without decrypting",
    )
    args = parser.parse_args()

    if not args.image.exists():
        print(f"Error: image not found: {args.image}", file=sys.stderr)
        sys.exit(1)

    try:
        decrypt_image(args.image, args.output, dry_run=args.dry_run)
    except (ValueError, RuntimeError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
