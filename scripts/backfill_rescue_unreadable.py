"""
Backfill ddrescue_unreadable_bytes for rescue_runs where the value is NULL.

Looks for a "--- ddrescuelog -t ---" section in each run's stored log and
parses the "bad:" or "errsize:" field.  Falls back to computing
total - rescued from the same section when "bad:" is absent.

Run on dev only.  --dry-run prints what would be set; --apply writes it.

Usage:
    DISCRIPPER_ENV=dev python3 scripts/backfill_rescue_unreadable.py --dry-run
    DISCRIPPER_ENV=dev python3 scripts/backfill_rescue_unreadable.py --apply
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
from common.models import RescueRun

# Patterns for fields in ddrescuelog -t output.
# Examples seen in practice:
#   bad:          5447680  (  0.12%)
#   errsize:      5447680  (  0.12%)
#   rescued:   4687339520  ( 99.88%)
#   total:     4692787200  (100%)
_BAD_RE      = re.compile(r"\bbad\s*:\s*(\d+)", re.IGNORECASE)
_ERRSIZE_RE  = re.compile(r"\berrsize\s*:\s*(\d+)", re.IGNORECASE)
_RESCUED_RE  = re.compile(r"\brescued\s*:\s*(\d+)", re.IGNORECASE)
_TOTAL_RE    = re.compile(r"\btotal\s*:\s*(\d+)", re.IGNORECASE)
# Also match inline progress lines like:  errsize:   5.33 MB  → need bytes, not human
# Skip those — they use human-readable units; only parse the ddrescuelog -t block.


def _parse_ddrescuelog_section(log: str) -> int | None:
    """Extract unreadable bytes from the '--- ddrescuelog -t ---' section."""
    idx = log.find("--- ddrescuelog -t ---")
    if idx == -1:
        return None
    section = log[idx:]
    # Try direct "bad:" field first.
    m = _BAD_RE.search(section)
    if m:
        return int(m.group(1))
    # Try "errsize:" field.
    m = _ERRSIZE_RE.search(section)
    if m:
        return int(m.group(1))
    # Fall back to total - rescued.
    m_r = _RESCUED_RE.search(section)
    m_t = _TOTAL_RE.search(section)
    if m_r and m_t:
        total   = int(m_t.group(1))
        rescued = int(m_r.group(1))
        if total >= rescued:
            return total - rescued
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply",   action="store_true")
    args = parser.parse_args()

    cfg = load_config()
    env = cfg.get("environment", "dev")
    if args.apply and env not in ("dev", "test"):
        print(f"ERROR: --apply is only permitted on dev (got {env!r})")
        sys.exit(1)

    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    rows = session.scalars(
        select(RescueRun).where(
            RescueRun.action == "ddrescue",
            RescueRun.ddrescue_unreadable_bytes.is_(None),
            RescueRun.log.isnot(None),
        )
    ).all()

    print(f"Found {len(rows)} ddrescue run(s) with NULL ddrescue_unreadable_bytes and a log.")
    updated = 0
    no_section = 0
    for run in rows:
        value = _parse_ddrescuelog_section(run.log or "")
        if value is None:
            print(f"  run {run.id}: no ddrescuelog -t section found — skipping")
            no_section += 1
            continue
        disc_id = run.disc_id or "?"
        date_str = run.created_at.strftime("%Y-%m-%d") if run.created_at else "?"
        print(f"  run {run.id} (disc={disc_id}, {date_str}): ddrescue_unreadable_bytes = {value:,} bytes")
        if args.apply:
            run.ddrescue_unreadable_bytes = value
            updated += 1

    if args.apply:
        session.commit()
        print(f"\nWritten: {updated} row(s).  Skipped (no section): {no_section}.")
    else:
        print(f"\nDry run complete.  Would update: {len(rows) - no_section} row(s).  Skipped: {no_section}.")

    session.close()


if __name__ == "__main__":
    main()
