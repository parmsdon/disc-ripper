#!/usr/bin/env python3
"""
One-off recovery script: restore discs that were incorrectly set to
'cancelled' when their most recent *completed* rip job actually ran.

Symptoms: disc.status = cancelled, but the disc's last job has
outcome = 'failed' (should be error) or outcome = 'clean'/'dirty'
(should be ripped).  This happened because a service restart re-queued
an errored disc, and the subsequent eject cancelled the retry job and
overwrote the disc's true status.

Usage:
    # Dry run (default) — prints what would change, makes no DB changes:
    DISCRIPPER_ENV=prod python3 scripts/fix_cancelled_discs.py

    # Apply changes:
    DISCRIPPER_ENV=prod python3 scripts/fix_cancelled_discs.py --apply
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from common.config import get_db_url, load_config
from common.models import Disc, DiscStatus


FIND_CANDIDATES_SQL = text("""
    SELECT
        d.id               AS disc_id,
        d.temp_name,
        d.status           AS current_status,
        rj.id              AS last_job_id,
        rj.outcome         AS last_job_outcome,
        rj.completed_at    AS last_job_completed_at
    FROM discs d
    JOIN rip_jobs rj ON rj.id = (
        SELECT id FROM rip_jobs
        WHERE disc_id = d.id
          AND status IN ('done', 'error')
        ORDER BY created_at DESC
        LIMIT 1
    )
    WHERE d.status = 'cancelled'
    ORDER BY d.id;
""")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", default=True, help="Print changes without writing (default)")
    parser.add_argument("--apply", action="store_true", help="Apply the fixes (default is dry run)")
    args = parser.parse_args()

    dry_run = not args.apply
    env = os.environ.get("DISCRIPPER_ENV", "dev")
    cfg = load_config(env)
    engine = create_engine(get_db_url(cfg))

    with Session(engine) as session:
        rows = session.execute(FIND_CANDIDATES_SQL).fetchall()

    if not rows:
        print("No discs found with status=cancelled that have a completed job.")
        return

    print(f"Found {len(rows)} disc(s) to fix:")
    print()

    changes = []
    for row in rows:
        outcome = row.last_job_outcome
        if outcome in ("clean", "dirty"):
            new_status = "ripped"
        elif outcome == "failed":
            new_status = "error"
        else:
            print(f"  disc #{row.disc_id} ({row.temp_name!r}): last job outcome={outcome!r} — skipping (unexpected outcome)")
            continue

        print(
            f"  disc #{row.disc_id} ({row.temp_name!r}): "
            f"cancelled → {new_status}  "
            f"[last job #{row.last_job_id}, outcome={outcome}, completed={row.last_job_completed_at}]"
        )
        changes.append((row.disc_id, new_status))

    if not changes:
        print("\nNothing to fix.")
        return

    if dry_run:
        print(f"\nDry run — {len(changes)} disc(s) would be updated. Pass --apply to commit.")
        return

    with Session(engine) as session:
        for disc_id, new_status in changes:
            disc = session.get(Disc, disc_id)
            if disc is None:
                print(f"  WARNING: disc #{disc_id} not found during apply — skipped")
                continue
            if disc.status != DiscStatus.cancelled:
                print(f"  disc #{disc_id}: status changed since scan ({disc.status.value}) — skipped")
                continue
            disc.status = DiscStatus[new_status]
        session.commit()

    print(f"\nApplied — {len(changes)} disc(s) updated.")


if __name__ == "__main__":
    main()
