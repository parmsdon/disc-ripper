#!/usr/bin/env python3
"""
Diagnose and optionally create missing encode jobs for ripped DVDs.

A missing encode job arises when an encode profile is added or enabled *after*
a disc was ripped: rip completion only creates jobs for whatever profiles are
enabled at that moment, so later-added profiles are never backfilled.

Usage:
    DISCRIPPER_ENV=prod python3 scripts/create_missing_encode_jobs.py
    DISCRIPPER_ENV=prod python3 scripts/create_missing_encode_jobs.py --disc 123
    DISCRIPPER_ENV=prod python3 scripts/create_missing_encode_jobs.py --create
    DISCRIPPER_ENV=prod python3 scripts/create_missing_encode_jobs.py --disc 123 --create

Without --create the script is read-only (dry-run): it reports every disc/profile
combination that is missing an encode job but writes nothing to the database.

With --create it inserts the missing jobs with status='queued'; the encoder
service will pick them up on its next poll.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import load_config, get_db_url
from common.models import (
    Catalog, Disc, DiscStatus, DiscType,
    EncodeJob, EncodeProfile, JobStatus,
    naive_utcnow,
)

_HAS_ISO_STATUSES = (
    DiscStatus.ripped, DiscStatus.encoding, DiscStatus.done,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report (and optionally create) missing encode jobs for ripped DVDs."
    )
    parser.add_argument("--disc", type=int, metavar="ID",
                        help="Restrict check to this disc ID only.")
    parser.add_argument("--create", action="store_true",
                        help="Create missing jobs (default: report only).")
    args = parser.parse_args()

    env = os.environ.get("DISCRIPPER_ENV", "dev")
    cfg = load_config(env)
    db_url = get_db_url(cfg)

    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)

    with Session() as s:
        dvd_profiles = {
            p.id: p
            for p in s.scalars(
                select(EncodeProfile).where(
                    EncodeProfile.media_type == "dvd",
                    EncodeProfile.enabled == True,  # noqa: E712
                )
            ).all()
        }

        if not dvd_profiles:
            print("No enabled DVD encode profiles found — nothing to check.")
            return

        disc_q = select(Disc).where(
            Disc.type == DiscType.dvd,
            Disc.catalog_id.isnot(None),
            Disc.status.in_(_HAS_ISO_STATUSES),
        )
        if args.disc:
            disc_q = disc_q.where(Disc.id == args.disc)

        discs = s.scalars(disc_q).all()
        print(f"Checking {len(discs)} catalogue-matched DVD disc(s) "
              f"against {len(dvd_profiles)} enabled profile(s)…\n")

        missing: list[tuple] = []  # (disc, profile, existing_statuses)
        for disc in discs:
            jobs = s.scalars(
                select(EncodeJob).where(EncodeJob.disc_id == disc.id)
            ).all()
            pid_to_jobs: dict[int, list] = {}
            for j in jobs:
                pid_to_jobs.setdefault(j.profile_id, []).append(j)

            for pid, prof in dvd_profiles.items():
                if pid not in pid_to_jobs:
                    missing.append((disc, prof, None))
                # Also flag if only cancelled/error jobs exist and nothing is queued/running/done
                elif not any(
                    j.status in (JobStatus.queued, JobStatus.running, JobStatus.done)
                    for j in pid_to_jobs[pid]
                ):
                    statuses = ", ".join(j.status.value for j in pid_to_jobs[pid])
                    missing.append((disc, prof, statuses))

        if not missing:
            print("No missing encode jobs — all discs have all enabled profiles covered.")
            return

        disc_ids_missing = {d.id for d, _, _ in missing}
        print(f"Found {len(missing)} missing encode job(s) across "
              f"{len(disc_ids_missing)} disc(s):\n")

        for disc, prof, existing_st in missing:
            cat = s.get(Catalog, disc.catalog_id)
            title = cat.title if cat else f"disc_{disc.id}"
            reason = (
                f"no job exists"
                if existing_st is None
                else f"only {existing_st} job(s) — no queued/running/done"
            )
            print(f"  Disc #{disc.id:4d}  {title}  [{disc.status.value}]")
            print(f"              → missing: {prof.name!r} (profile_id={prof.id})  ({reason})")

        if not args.create:
            print(f"\nRun with --create to queue {len(missing)} encode job(s).")
            return

        print(f"\nCreating {len(missing)} encode job(s)…")
        created = 0
        for disc, prof, _ in missing:
            job = EncodeJob(
                disc_id=disc.id,
                profile_id=prof.id,
                track_id=None,
                status=JobStatus.queued,
                source_file=disc.raw_path,
                created_at=naive_utcnow(),
            )
            s.add(job)
            created += 1

        s.commit()
        print(f"Done — {created} encode job(s) queued.")


if __name__ == "__main__":
    main()
