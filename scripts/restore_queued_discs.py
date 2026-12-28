#!/usr/bin/env python3
"""
Restore discs stuck at status=queued with no active rip job.

Finds discs where:
  - status = queued
  - drive_id IS NULL  (not in any drive)
  - at least one queued rip job exists

For each disc, cancels the orphaned queued jobs and restores the disc's status
using the same logic as _restore_disc_status (last finished rip job outcome).

Usage:
    python3 scripts/restore_queued_discs.py           # dry-run (default)
    python3 scripts/restore_queued_discs.py --apply   # apply changes
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

os.environ.setdefault("DISCRIPPER_ENV", "prod")

from sqlalchemy import select, create_engine
from sqlalchemy.orm import Session

from common.config import load_config, get_db_url
from common.models import Disc, DiscStatus, DiscType, EncodeJob, JobStatus, RipJob, RipQuality


def _ripped_or_done(session, disc) -> DiscStatus:
    encode_jobs = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    if encode_jobs and all(ej.status == JobStatus.done for ej in encode_jobs):
        return DiscStatus.done
    return DiscStatus.ripped


def _dirty_iso_exists(disc, datastore_root: str) -> bool:
    disc_label = disc.volume_label or f"disc_{disc.id}"
    iso_path = Path(datastore_root) / disc.raw_path / f"{disc_label}.iso"
    return iso_path.is_file()


def infer_restored_status(session, disc, datastore_root):
    """Determine what status the disc should have after cancelling orphaned jobs."""
    if disc.type == DiscType.dvd:
        if (disc.rip_quality in ("clean", "dirty", "rescued")
                and disc.raw_path is not None
                and datastore_root is not None
                and _dirty_iso_exists(disc, datastore_root)):
            return _ripped_or_done(session, disc)

    if disc.type == DiscType.cd:
        has_usable = any(
            t.rip_quality in (RipQuality.good, RipQuality.imperfect)
            for t in disc.tracks
        )
        if has_usable:
            return _ripped_or_done(session, disc)

    last_done = session.scalars(
        select(RipJob)
        .where(
            RipJob.disc_id == disc.id,
            RipJob.status.in_([JobStatus.done, JobStatus.error]),
        )
        .order_by(RipJob.created_at.desc())
        .limit(1)
    ).first()
    if last_done is not None:
        return (
            _ripped_or_done(session, disc)
            if last_done.outcome in ("clean", "dirty")
            else DiscStatus.error
        )
    return DiscStatus.cancelled


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Apply changes (default: dry-run)")
    args = parser.parse_args()

    cfg = load_config()
    datastore_root = cfg.get("storage", {}).get("datastore_root")
    engine = create_engine(get_db_url(cfg))

    with Session(engine) as session:
        stuck_discs = session.scalars(
            select(Disc)
            .where(
                Disc.status == DiscStatus.queued,
                Disc.drive_id.is_(None),
                select(RipJob.id).where(
                    RipJob.disc_id == Disc.id,
                    RipJob.status == JobStatus.queued,
                ).correlate(Disc).exists(),
            )
            .order_by(Disc.id)
        ).all()

        if not stuck_discs:
            print("No stuck-queued discs found.")
            return

        print(f"Found {len(stuck_discs)} disc(s) stuck at queued with no active rip job:\n")

        for disc in stuck_discs:
            queued_jobs = session.scalars(
                select(RipJob).where(
                    RipJob.disc_id == disc.id,
                    RipJob.status == JobStatus.queued,
                )
            ).all()
            restored = infer_restored_status(session, disc, datastore_root)
            title = disc.temp_name or disc.volume_label or f"disc #{disc.id}"
            job_ids = [j.id for j in queued_jobs]
            print(f"  Disc #{disc.id}  {title!r}")
            print(f"    rip_quality={disc.rip_quality!r}  rip_method={disc.rip_method!r}")
            print(f"    queued job(s): {job_ids}")
            print(f"    would restore: queued → {restored.value}")
            print()

            if args.apply:
                for job in queued_jobs:
                    job.status = JobStatus.cancelled
                    job.outcome = "cancelled"
                    job.error_message = "Disc not in any drive; cancelling orphaned queued job"
                disc.status = restored

        if args.apply:
            session.commit()
            print(f"Applied: {len(stuck_discs)} disc(s) updated.")
        else:
            print("Dry-run — pass --apply to apply changes.")


if __name__ == "__main__":
    main()
