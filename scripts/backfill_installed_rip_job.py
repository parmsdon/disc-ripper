"""One-time backfill: populate discs.installed_rip_job_id for existing
clean/dirty discs that were ripped before the column was added.

For each disc where installed_rip_job_id IS NULL and rip_quality IN
('clean', 'dirty'), sets installed_rip_job_id to the most recent done
RipJob whose outcome matches the rip_quality.

Ambiguous discs (more than one done matching-outcome job) are reported;
the most recent job is still chosen as the best-available guess.

Skips:
  - rip_quality = 'rescued'  (no RipJob produced that ISO)
  - rip_quality IS NULL or other values
  - discs with installed_rip_job_id already set

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/backfill_installed_rip_job.py --dry-run
    DISCRIPPER_ENV=dev  python3 scripts/backfill_installed_rip_job.py --apply
    DISCRIPPER_ENV=prod python3 scripts/backfill_installed_rip_job.py --dry-run
    DISCRIPPER_ENV=prod python3 scripts/backfill_installed_rip_job.py --apply
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import Disc, JobStatus, RipJob


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill discs.installed_rip_job_id from existing rip jobs"
    )
    parser.add_argument("--dry-run", action="store_true", default=True,
                        help="Print changes without writing (default)")
    parser.add_argument("--apply", action="store_true",
                        help="Write to DB (default is dry-run)")
    args = parser.parse_args()
    dry_run = not args.apply

    cfg = load_config()
    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    discs = session.scalars(
        select(Disc).where(
            Disc.installed_rip_job_id.is_(None),
            Disc.rip_quality.in_(["clean", "dirty"]),
        )
    ).all()

    updated = skipped_no_job = ambiguous = 0

    for disc in discs:
        matching_jobs = session.scalars(
            select(RipJob)
            .where(
                RipJob.disc_id == disc.id,
                RipJob.status == JobStatus.done,
                RipJob.outcome == disc.rip_quality,
            )
            .order_by(RipJob.created_at.desc())
        ).all()

        if not matching_jobs:
            print(f"  SKIP disc {disc.id!s:>6} ({disc.temp_name or disc.volume_label!r}): "
                  f"no done {disc.rip_quality!r} job found")
            skipped_no_job += 1
            continue

        chosen = matching_jobs[0]
        is_ambiguous = len(matching_jobs) > 1

        if is_ambiguous:
            ambiguous += 1
            job_ids = [j.id for j in matching_jobs]
            print(f"  AMBIGUOUS disc {disc.id!s:>6} ({disc.temp_name or disc.volume_label!r}): "
                  f"multiple {disc.rip_quality!r} jobs {job_ids} → choosing most-recent job {chosen.id}")
        else:
            print(f"  WOULD SET disc {disc.id!s:>6} ({disc.temp_name or disc.volume_label!r}): "
                  f"installed_rip_job_id = {chosen.id} "
                  f"({disc.rip_quality}, {chosen.unreadable_bytes or 0} unreadable bytes)")

        if not dry_run:
            disc.installed_rip_job_id = chosen.id
        updated += 1

    if not dry_run:
        session.commit()
        print(f"\nUpdated {updated}, skipped {skipped_no_job} (no matching job), "
              f"{ambiguous} ambiguous (chose most-recent).")
    else:
        print(f"\nDry run: would update {updated}, skip {skipped_no_job}, "
              f"{ambiguous} ambiguous.")
        print("Re-run with --apply to write.")

    session.close()


if __name__ == "__main__":
    main()
