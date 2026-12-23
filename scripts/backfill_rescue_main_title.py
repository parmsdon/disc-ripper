"""
Backfill rescue_runs.main_title_unreadable_bytes for ddrescue and
make_iso_and_replace runs where the column is NULL and the required files
still exist on disk.

For ddrescue runs:  uses {disc_id}.map and {disc_id}.img from the rescue folder.
  Covers any terminal status (done, cancelled, failed, interrupted) — the
  mapfile + img reflect the state at that point.
For make_iso_and_replace runs: uses {disc_id}.map from the rescue folder and
  the installed ISO at disc.raw_path (done runs only).

Runs that cannot be computed (files gone, tools unavailable, parse failure)
are reported with the reason but not treated as errors.

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/backfill_rescue_main_title.py --dry-run
    DISCRIPPER_ENV=dev  python3 scripts/backfill_rescue_main_title.py --apply
    DISCRIPPER_ENV=prod python3 scripts/backfill_rescue_main_title.py --dry-run
    DISCRIPPER_ENV=prod python3 scripts/backfill_rescue_main_title.py --apply

    # Recompute and overwrite existing figures (earlier figures may be wrong due
    # to the -l-/ bug that missed non-tried/non-trimmed sectors):
    DISCRIPPER_ENV=dev  python3 scripts/backfill_rescue_main_title.py --recompute --dry-run
    DISCRIPPER_ENV=prod python3 scripts/backfill_rescue_main_title.py --recompute --apply
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import Disc, RescueFile, RescueRun
from ripper_service.rescue_worker import _analyze_main_title_loss


def _find_rescue_folder(disc_id: int, rescue_dir: Path, rescue_files: "dict[int, str]") -> "Path | None":
    """Return the rescue work folder for a disc, or None if not found."""
    folder_name = rescue_files.get(disc_id)
    if folder_name:
        p = rescue_dir / folder_name
        if p.is_dir():
            return p
    # Fallback: scan rescue_dir for {disc_id}-* directories.
    for entry in rescue_dir.iterdir():
        if entry.is_dir() and entry.name.startswith(f"{disc_id}-"):
            return entry
    return None


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill rescue_runs.main_title_unreadable_bytes from map/img files"
    )
    parser.add_argument("--dry-run", action="store_true", default=True, help="Print changes without writing (default)")
    parser.add_argument("--apply", action="store_true", help="Write to DB (default is dry-run)")
    parser.add_argument("--recompute", action="store_true",
                        help="Recompute and overwrite existing non-null figures (use after fixing the -l-/ bug)")
    args = parser.parse_args()
    dry_run = not args.apply

    cfg = load_config()
    rescue_dir_str = cfg.get("storage", {}).get("rescue_dir", "")
    if not rescue_dir_str:
        print("NOTE: storage.rescue_dir not configured — no rescue files to analyze. 0 runs updated.")
        return
    rescue_dir = Path(rescue_dir_str)
    if not rescue_dir.is_dir():
        print(f"NOTE: rescue_dir {rescue_dir} does not exist — no rescue files to analyze. 0 runs updated.")
        return

    datastore_root = Path(cfg["storage"]["datastore_root"])

    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    # Pre-load RescueFile folder names for quick lookup.
    rescue_files: dict[int, str] = {
        rf.disc_id: rf.folder
        for rf in session.scalars(select(RescueFile).where(RescueFile.disc_id.isnot(None)))
    }

    # Ddrescue: any terminal status (done/cancelled/failed/interrupted) where
    # mapfile + img may still exist and main_title is not yet recorded.
    # Make ISO: done runs only (uses installed ISO, not the img file).
    # With --recompute, also overwrite existing non-null figures.
    _ddr_statuses = ["done", "cancelled", "failed", "interrupted"]
    _null_filter = (
        []  # no filter: select all runs (recompute existing too)
        if args.recompute
        else [RescueRun.main_title_unreadable_bytes.is_(None)]
    )
    runs = session.scalars(
        select(RescueRun).where(
            *_null_filter,
            RescueRun.action.in_(["ddrescue", "make_iso_and_replace"]),
            RescueRun.disc_id.isnot(None),
        ).where(
            (RescueRun.action == "make_iso_and_replace") & (RescueRun.status == "done")
            | (RescueRun.action == "ddrescue") & (RescueRun.status.in_(_ddr_statuses))
        ).order_by(RescueRun.id)
    ).all()

    updated = skipped_gone = skipped_failed = 0

    for run in runs:
        disc_id = run.disc_id
        disc = session.get(Disc, disc_id)

        work_folder = _find_rescue_folder(disc_id, rescue_dir, rescue_files)
        map_path = work_folder / f"{disc_id}.map" if work_folder else None

        if run.action == "ddrescue":
            img_path = work_folder / f"{disc_id}.img" if work_folder else None
            if not (map_path and map_path.exists() and img_path and img_path.exists()):
                missing = []
                if not (map_path and map_path.exists()):
                    missing.append("mapfile")
                if not (img_path and img_path.exists()):
                    missing.append("img")
                status_label = f"{run.status}" if run.status != "done" else ""
                label_part = f" ({status_label})" if status_label else ""
                print(f"  SKIP run {run.id} disc {disc_id} (ddrescue{label_part}): {', '.join(missing)} not found")
                skipped_gone += 1
                continue
            analysis_img = img_path

        elif run.action == "make_iso_and_replace":
            # For make_iso runs, analyse against the installed ISO.
            # The mapfile from the rescue folder is still needed for unread extents.
            iso_path = None
            if disc and disc.raw_path:
                iso_dir = datastore_root / disc.raw_path
                if iso_dir.is_dir():
                    isos = list(iso_dir.glob("*.iso"))
                    if isos:
                        iso_path = isos[0]
            if not (map_path and map_path.exists()):
                print(f"  SKIP run {run.id} disc {disc_id} (make_iso_and_replace): mapfile not found")
                skipped_gone += 1
                continue
            if iso_path is None:
                print(f"  SKIP run {run.id} disc {disc_id} (make_iso_and_replace): installed ISO not found")
                skipped_gone += 1
                continue
            analysis_img = iso_path

        else:
            skipped_failed += 1
            continue

        try:
            result = _analyze_main_title_loss(map_path, analysis_img)
        except Exception as exc:
            print(f"  ERROR run {run.id} disc {disc_id}: analysis raised {exc}")
            skipped_failed += 1
            continue

        if result is None:
            disc_label = disc.temp_name if disc else str(disc_id)
            print(f"  SKIP run {run.id} disc {disc_id} ({disc_label!r}): analysis returned None (tool unavailable or parse failed)")
            skipped_failed += 1
            continue

        mb = result / 1_048_576
        disc_label = disc.temp_name if disc else str(disc_id)
        is_overwrite = run.main_title_unreadable_bytes is not None
        if dry_run:
            action_word = "WOULD RECOMPUTE" if is_overwrite else "WOULD SET"
        else:
            action_word = "RECOMPUTE" if is_overwrite else "SET"
        status_word = "intact" if result == 0 else f"{mb:.2f} MB in main title"
        old_note = f" (was {run.main_title_unreadable_bytes})" if is_overwrite else ""
        print(f"  {action_word} run {run.id} disc {disc_id} ({disc_label!r}) {run.action}: {result} bytes — {status_word}{old_note}")
        if not dry_run:
            run.main_title_unreadable_bytes = result
        updated += 1

    if not dry_run:
        session.commit()
        print(f"\nUpdated {updated} runs. Skipped: {skipped_gone} (files gone), {skipped_failed} (analysis failed).")
    else:
        print(f"\nDry run: would update {updated} runs. Skipped: {skipped_gone} (files gone), {skipped_failed} (analysis failed).")
        print("Re-run with --apply to write.")

    session.close()


if __name__ == "__main__":
    main()
