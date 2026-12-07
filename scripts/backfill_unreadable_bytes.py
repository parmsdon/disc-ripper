"""
One-time backfill: populate rip_jobs.unreadable_bytes from stored dvdbackup logs.

For every rip_job row where unreadable_bytes IS NULL and log IS NOT NULL and
dvdbackup_outcome IN ('clean', 'dirty'), parse 'padding N blocks' from the
stored log and write N×2048 bytes as the figure. Jobs whose log is absent or
whose outcome is not from dvdbackup (e.g. makemkv-only) are skipped.

Run separately on dev and prod.

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --dry-run
    DISCRIPPER_ENV=dev  python3 scripts/backfill_unreadable_bytes.py --apply
    DISCRIPPER_ENV=prod python3 scripts/backfill_unreadable_bytes.py --dry-run
    DISCRIPPER_ENV=prod python3 scripts/backfill_unreadable_bytes.py --apply
"""

import argparse
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import JobStatus, RipJob

_PADDING_RE = re.compile(r"padding\s+(\d+)\s+blocks", re.IGNORECASE)

DVDBACKUP_OUTCOMES = {"clean", "dirty", "timed_out"}


def _parse_bytes(log: str) -> int:
    return sum(int(m.group(1)) for m in _PADDING_RE.finditer(log)) * 2048


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill rip_jobs.unreadable_bytes from dvdbackup logs")
    parser.add_argument("--apply", action="store_true", help="Write to DB (default is dry-run)")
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

    session.close()


if __name__ == "__main__":
    main()
