"""
One-time backfill: populate rip_jobs.unreadable_bytes and
rip_jobs.main_title_unreadable_bytes from stored dvdbackup logs.

For every rip_job row where unreadable_bytes IS NULL and log IS NOT NULL and
dvdbackup_outcome IN ('clean', 'dirty'), parse 'padding N blocks' from the
stored log and write N×2048 bytes as the figure. Jobs whose log is absent or
whose outcome is not from dvdbackup (e.g. makemkv-only) are skipped.

With --main-title: also backfill main_title_unreadable_bytes for dirty rip jobs
that have an installed ISO on disk. Uses isoinfo to find VOB extents in the
installed ISO and cross-references with dvdbackup error lines. Requires isoinfo
to be available.

Run separately on dev and prod.

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --dry-run
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --apply
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --dry-run --main-title
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --apply --main-title
    DISCRIPPER_ENV=prod python3 scripts/backfill_unreadable_bytes.py --dry-run
    DISCRIPPER_ENV=prod python3 scripts/backfill_unreadable_bytes.py --apply
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import Disc, JobStatus, RipJob

_PADDING_RE = re.compile(r"padding\s+(\d+)\s+blocks", re.IGNORECASE)

DVDBACKUP_OUTCOMES = {"clean", "dirty", "timed_out"}


def _parse_bytes(log: str) -> int:
    return sum(int(m.group(1)) for m in _PADDING_RE.finditer(log)) * 2048


def _isoinfo_vts_sizes(iso_path: str) -> "dict[int, int] | None":
    """Return {vts_num: total_vob_bytes} from an installed ISO using isoinfo.
    Returns None if isoinfo fails or the ISO doesn't exist.
    """
    try:
        result = subprocess.run(
            ["isoinfo", "-l", "-i", iso_path],
            capture_output=True, text=True, timeout=60,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None

    # isoinfo -l lines look like:
    #   -r--r--r--   1 0        0       1073709056 Oct 10 2001 VTS_01_1.VOB;1
    # The file size is the large decimal number before the date field.
    # Picking the first non-zero integer would hit the link count (1) instead.
    _size_re = re.compile(
        r"\s(\d{4,})\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|\d{4}-\d{2}-\d{2})",
    )
    vts_sizes: dict[int, int] = {}
    for line in result.stdout.splitlines():
        fname_m = re.search(r"\bVTS_(\d+)_\d+\.VOB(?:;\d+)?", line, re.IGNORECASE)
        if not fname_m:
            continue
        size_m = _size_re.search(line)
        if not size_m:
            continue
        vts_num = int(fname_m.group(1))
        vts_sizes[vts_num] = vts_sizes.get(vts_num, 0) + int(size_m.group(1))

    return vts_sizes or None


def _parse_vts_loss(log: str, main_vts: int) -> int:
    """Sum padding bytes in log attributed to main_vts.

    dvdbackup emits 'Error reading … VTS_XX_Y.VOB' on one line and
    'padding N blocks' on the following line (separate lines, not 'count N'
    on the same line). We track the last-seen VTS and attribute padding to it.
    """
    _vts_re = re.compile(r"Error reading.*?VTS_(\d+)_\d+\.VOB", re.IGNORECASE)
    _pad_re = re.compile(r"padding\s+(\d+)\s+blocks", re.IGNORECASE)
    current_vts: "int | None" = None
    total = 0
    for line in log.splitlines():
        vts_m = _vts_re.search(line)
        if vts_m:
            current_vts = int(vts_m.group(1))
        pad_m = _pad_re.search(line)
        if pad_m and current_vts is not None:
            if current_vts == main_vts:
                total += int(pad_m.group(1)) * 2048
    return total


def _compute_main_title_loss(log: str, iso_path: str) -> "int | None":
    """Compute bytes of main feature lost using dvdbackup log + isoinfo on ISO."""
    vts_sizes = _isoinfo_vts_sizes(iso_path)
    if not vts_sizes:
        return None
    main_vts = max(vts_sizes, key=vts_sizes.get)
    return _parse_vts_loss(log, main_vts)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill rip_jobs.unreadable_bytes from dvdbackup logs")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Print changes without writing (default)")
    parser.add_argument("--apply", action="store_true", help="Write to DB (default is dry-run)")
    parser.add_argument("--main-title", action="store_true",
                        help="Also backfill main_title_unreadable_bytes for dirty rip jobs")
    args = parser.parse_args()
    dry_run = not args.apply

    cfg = load_config()
    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    rows = session.scalars(
        select(RipJob).where(
            RipJob.unreadable_bytes.is_(None),
            RipJob.log.isnot(None),
            RipJob.status == JobStatus.done,
        )
    ).all()

    updated = skipped = errored = 0
    for job in rows:
        if job.dvdbackup_outcome not in DVDBACKUP_OUTCOMES:
            skipped += 1
            continue
        try:
            figure = _parse_bytes(job.log)
        except Exception as exc:
            print(f"  ERROR job {job.id} disc {job.disc_id}: {exc}")
            errored += 1
            continue

        mb = figure / 1_048_576
        action = "WOULD SET" if dry_run else "SET"
        print(f"  {action} job {job.id} disc {job.disc_id} dvdbackup_outcome={job.dvdbackup_outcome}: {figure} bytes ({mb:.2f} MB)")
        if not dry_run:
            job.unreadable_bytes = figure
        updated += 1

    if not dry_run:
        session.commit()
        print(f"\nUpdated {updated} rows, skipped {skipped} (non-dvdbackup), errors {errored}.")
    else:
        print(f"\nDry run: would update {updated} rows, skip {skipped} (non-dvdbackup), {errored} errors.")
        print("Re-run with --apply to write.")

    if args.main_title:
        print("\n── Main-title backfill ─────────────────────────────────────────────────────")
        datastore_root = Path(cfg["storage"]["datastore_root"])
        mt_rows = session.scalars(
            select(RipJob).where(
                RipJob.main_title_unreadable_bytes.is_(None),
                RipJob.log.isnot(None),
                RipJob.status == JobStatus.done,
                RipJob.dvdbackup_outcome == "dirty",
                RipJob.disc_id.isnot(None),
            )
        ).all()
        mt_updated = mt_skipped = mt_errored = 0
        for job in mt_rows:
            disc = session.get(Disc, job.disc_id)
            if disc is None or not disc.raw_path:
                mt_skipped += 1
                continue
            iso_dir = datastore_root / disc.raw_path
            # Find .iso file in that directory
            iso_files = list(iso_dir.glob("*.iso")) if iso_dir.is_dir() else []
            if not iso_files:
                print(f"  SKIP job {job.id} disc {job.disc_id}: no ISO at {iso_dir}")
                mt_skipped += 1
                continue
            iso_path = str(iso_files[0])
            try:
                lost = _compute_main_title_loss(job.log, iso_path)
            except Exception as exc:
                print(f"  ERROR job {job.id} disc {job.disc_id}: {exc}")
                mt_errored += 1
                continue
            if lost is None:
                print(f"  SKIP job {job.id} disc {job.disc_id}: could not analyze (isoinfo failed or no VTS data)")
                mt_skipped += 1
                continue
            action = "WOULD SET" if dry_run else "SET"
            print(f"  {action} job {job.id} disc {job.disc_id}: main_title_unreadable={lost} bytes ({lost/1_048_576:.2f} MB)")
            if not dry_run:
                job.main_title_unreadable_bytes = lost
            mt_updated += 1

        if not dry_run:
            session.commit()
            print(f"\nMain-title: updated {mt_updated}, skipped {mt_skipped}, errors {mt_errored}.")
        else:
            print(f"\nMain-title dry run: would update {mt_updated}, skip {mt_skipped}, errors {mt_errored}.")
            print("Re-run with --apply --main-title to write.")

    session.close()


if __name__ == "__main__":
    main()
