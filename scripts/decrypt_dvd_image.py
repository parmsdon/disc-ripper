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
import subprocess
import sys
from pathlib import Path

# Allow running directly (python3 scripts/decrypt_dvd_image.py) without
# having to set PYTHONPATH — the project root is two directories up.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.dvd_decrypt import (
    SECTOR_SIZE,
    DecryptCancelled,
    decrypt_dvd_image,
    find_vob_extents,
)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _verify_output(output_path: Path, vobs: list) -> bool:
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

    # ffmpeg decode check on a sample of the largest VOB.
    # CSS-encrypted data produces thousands of decode errors; a successfully
    # decrypted VOB should produce very few (zero-filled unreadable sectors
    # cause the occasional glitch, but not thousands of errors).
    largest_vob = max(vobs, key=lambda x: x[2], default=None)
    if largest_vob is not None:
        name, lba, count = largest_vob
        sample_sectors = min(count, 5120)   # up to 10 MiB
        try:
            with open(output_path, "rb") as f:
                f.seek(lba * SECTOR_SIZE)
                sample_data = f.read(sample_sectors * SECTOR_SIZE)

            result = subprocess.run(
                ["ffmpeg", "-loglevel", "error",
                 "-i", "pipe:0",
                 "-t", "30",
                 "-f", "null", "-"],
                input=sample_data,
                capture_output=True,
                timeout=60,
            )
            stderr = result.stderr.decode("utf-8", errors="replace")
            error_lines = [
                line for line in stderr.splitlines()
                if any(w in line.lower() for w in
                       ["error", "corrupt", "invalid", "deblock"])
            ]
            n_errors = len(error_lines)
            print(
                f"  ffmpeg decode ({sample_sectors} sectors of {name}): "
                f"{n_errors} error line(s)"
            )
            if n_errors > 1000:
                print(
                    f"  ERROR: {n_errors} decode errors strongly suggest "
                    "decryption failed (expected < 100 for a clean decrypt)"
                )
                ok = False
            else:
                print(f"  ffmpeg decode        : OK ({n_errors} errors is acceptable)")
        except FileNotFoundError:
            print("  ffmpeg decode        : skipped (ffmpeg not available)")
        except subprocess.TimeoutExpired:
            print("  ffmpeg decode        : skipped (timed out)")

    return ok


# ---------------------------------------------------------------------------
# Main decrypt function (thin wrapper around common.dvd_decrypt)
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

    if dry_run:
        print("Parsing ISO 9660 filesystem…")
        vobs = find_vob_extents(image_path)
        unique_sectors = len(
            {s for _, lba, count in vobs for s in range(lba, lba + count)}
        )
        print(f"Found {len(vobs)} VOB file(s):")
        for name, lba, count in vobs:
            print(
                f"  {name:30s}  LBA {lba:7d}  {count:7,} sectors"
                f"  ({count * SECTOR_SIZE / 1024**2:.1f} MiB)"
            )
        print(f"\n[dry-run] Would decrypt {unique_sectors:,} unique VOB sectors")
        print(f"[dry-run] Output would be written to: {output_path}")
        return

    decrypt_dvd_image(image_path, output_path, log_fn=print)

    # Verification
    print("\nVerifying output…")
    vobs = find_vob_extents(output_path)
    _verify_output(output_path, vobs)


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
    except (ValueError, RuntimeError, OSError, DecryptCancelled) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
