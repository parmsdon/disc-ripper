"""
Backfill ddrescue_unreadable_bytes for rescue_runs where the value is NULL.

Reads from two sources, in order:
  1. The raw log file on disk at <rescue_dir>/<disc_id>-<fp>/run_<id>.log
     (preferred — contains the full unprocessed ddrescuelog -t output).
  2. The DB tail (run.log column) — a 50 KB processed tail, used as fallback
     when the log file is not accessible or not found.

Looks for a "--- ddrescuelog -t ---" section in the log and parses the
"bad:" or "errsize:" field.  Falls back to computing total - rescued from
the same section when "bad:" is absent.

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
from common.models import Disc, RescueRun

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


def _parse_ddrescuelog_section(log: str) -> "tuple[int | None, str]":
    """Extract unreadable bytes from the '--- ddrescuelog -t ---' section.

    Returns (value_or_None, source_description).
    """
    idx = log.find("--- ddrescuelog -t ---")
    if idx == -1:
        return None, "no ddrescuelog -t section found"
    section = log[idx:]
    # Try direct "bad:" field first.
    m = _BAD_RE.search(section)
    if m:
        return int(m.group(1)), "bad: field"
    # Try "errsize:" field.
    m = _ERRSIZE_RE.search(section)
    if m:
        return int(m.group(1)), "errsize: field"
    # Fall back to total - rescued.
    m_r = _RESCUED_RE.search(section)
    m_t = _TOTAL_RE.search(section)
    if m_r and m_t:
        total   = int(m_t.group(1))
        rescued = int(m_r.group(1))
        if total >= rescued:
            return total - rescued, "total-rescued"
    return None, "ddrescuelog -t section present but content not parseable"


def _read_log_file(rescue_dir: "str | None", run: RescueRun, session) -> "tuple[str, str]":
    """Try to read the raw log file for a rescue run.

    Returns (text, source) where source describes where the text came from.
    Falls back to the DB tail when the file is inaccessible.
    """
    if rescue_dir:
        disc = session.get(Disc, run.disc_id) if run.disc_id else None
        if disc and disc.disc_fingerprint:
            safe_fp = disc.disc_fingerprint.replace(":", "-")
            log_path = Path(rescue_dir) / f"{disc.id}-{safe_fp}" / f"run_{run.id}.log"
            if log_path.exists():
                try:
                    text = log_path.read_text(errors="replace")
                    return text, f"file:{log_path}"
                except OSError as exc:
                    pass  # fall through to DB
    db_text = run.log or ""
    return db_text, "db-tail"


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

    rescue_dir = cfg.get("storage", {}).get("rescue_dir") or None

    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    rows = session.scalars(
        select(RescueRun).where(
            RescueRun.action.in_(["ddrescue", "retry_bad_sectors"]),
            RescueRun.ddrescue_unreadable_bytes.is_(None),
        )
    ).all()

    print(f"Found {len(rows)} ddrescue/retry run(s) with NULL ddrescue_unreadable_bytes.")
    if rescue_dir:
        print(f"Log file source: {rescue_dir} (falls back to DB tail when file absent)")
    else:
        print("Log file source: DB tail only (rescue_dir not configured)")
    updated = 0
    skipped = 0
    for run in rows:
        log_text, log_source = _read_log_file(rescue_dir, run, session)
        value, parse_detail = _parse_ddrescuelog_section(log_text)
        disc_id = run.disc_id or "?"
        date_str = run.created_at.strftime("%Y-%m-%d") if run.created_at else "?"
        if value is None:
            print(f"  run {run.id} (disc={disc_id}, {date_str}) [{log_source}]: {parse_detail} — skipping")
            skipped += 1
            continue
        print(f"  run {run.id} (disc={disc_id}, {date_str}) [{log_source}] via {parse_detail}: "
              f"ddrescue_unreadable_bytes = {value:,} bytes")
        if args.apply:
            run.ddrescue_unreadable_bytes = value
            updated += 1

    if args.apply:
        session.commit()
        print(f"\nWritten: {updated} row(s).  Skipped: {skipped}.")
    else:
        print(f"\nDry run complete.  Would update: {len(rows) - skipped} row(s).  Skipped: {skipped}.")

    session.close()


if __name__ == "__main__":
    main()
