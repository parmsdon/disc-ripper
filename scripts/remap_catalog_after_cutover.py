"""
One-time catalogue remap after the My Movies server cutover (W2008 → Win11).

The 13 Dec 2026 sync re-keyed catalogue rows by the new Win11 server's intId
values, overwriting the data in existing rows while disc.catalog_id FKs still
pointed to those rows (now holding wrong titles).

This script:

1. Queries both My Movies servers to build a shelf-number bridge:
       old_intId → (shelf, title)  [from mymovies_w2008]
       shelf → new_intId            [from mymovies (Win11)]

2. For each disc with a catalog_id:
   - Looks up old server via catalog.mymovies_id = old_intId → shelf number
   - Finds the new server's intId at that shelf → new title
   - Finds the catalog row keyed on that new intId → new catalog.id
   - Verifies titles match; if so, stages update of disc.catalog_id

3. After relinking, identifies stale catalogue rows (old-server intIds that don't
   exist on the new server) and deletes them iff no disc still links to them.

4. Reports: relinked, already correct, title mismatches, shelf-not-found,
   unlinked discs, stale rows deleted, stale rows kept.

5. With --apply: saves rollback CSV to logs/<timestamp>_catalog_remap.csv, then
   writes all disc.catalog_id updates and deletes in one transaction.

Usage:
    DISCRIPPER_ENV=dev  python3 scripts/remap_catalog_after_cutover.py
    DISCRIPPER_ENV=dev  python3 scripts/remap_catalog_after_cutover.py --apply
    DISCRIPPER_ENV=prod python3 scripts/remap_catalog_after_cutover.py [--apply]
    (run prod on the app/DB machine where the DB is reachable)

Never writes to either My Movies database.
"""

import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import pyodbc
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, load_config
from common.models import Catalog, Disc

pyodbc.pooling = False

_MM_SQL = """
    SELECT t.intId, tp.intCollectionNumber, t.nvcLocalTitle
    FROM tblTitles t
    JOIN (
        SELECT intTitle, MIN(intCollectionNumber) AS intCollectionNumber
        FROM tblTitlePersonal
        GROUP BY intTitle
    ) tp ON tp.intTitle = t.intId
"""

_MM_DB = "My Movies"


class StagedUpdate(NamedTuple):
    disc_id: int
    old_catalog_id: int
    new_catalog_id: int
    old_title: str
    new_title: str
    shelf: int


def _fetch_mm_map(section: str, cfg: dict) -> dict:
    """Query a My Movies server. Returns {intId: (shelf, title)}."""
    mm = cfg["mymovies"]
    conn_str = (
        f"DRIVER={{FreeTDS}};SERVERNAME={section};"
        f"DATABASE={_MM_DB};UID={mm['username']};PWD={mm['password']};TDS_Version=7.3;"
    )
    conn = pyodbc.connect(conn_str, autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(_MM_SQL)
        return {row[0]: (row[1], row[2]) for row in cur.fetchall()}
    finally:
        conn.close()


def compute_remaps(session, old_map: dict, new_map: dict) -> tuple:
    """
    Compute what disc.catalog_id changes are needed.

    old_map: {intId: (shelf, title)} from the old (mymovies_w2008) server
    new_map: {intId: (shelf, title)} from the new (mymovies) server

    Returns:
        staged:          list[StagedUpdate]
        already_correct: list[(disc_id, catalog_id, title)]
        mismatches:      list[(disc_id, shelf, old_title, new_title)]
        not_found:       list[(disc_id, old_mymovies_id, reason)]
        unlinked:        list[disc_id]
        stale_delete:    list[Catalog]  — stale rows with no remaining disc link
        stale_keep:      list[(Catalog, [disc_ids])]  — stale rows that still have links
    """
    # Build new-server lookup: shelf → (intId, title)
    new_shelf_to_id: dict = {}
    for intid, (shelf, title) in new_map.items():
        new_shelf_to_id[shelf] = (intid, title)

    # Build set of new-server intIds (as strings) for stale-row detection
    new_intid_strs = {str(intid) for intid in new_map}

    staged: list = []
    already_correct: list = []
    mismatches: list = []
    not_found: list = []
    unlinked: list = []

    # Collect all disc updates to know final catalog_id state for stale detection
    disc_to_new_cat: dict = {}  # disc_id → new catalog_id after apply

    all_discs = session.scalars(select(Disc)).all()

    for disc in all_discs:
        if disc.catalog_id is None:
            unlinked.append(disc.id)
            continue

        cat = session.get(Catalog, disc.catalog_id)
        if cat is None:
            not_found.append((disc.id, None, "catalog row missing"))
            continue

        old_mymovies_id = cat.mymovies_id
        if old_mymovies_id is None:
            not_found.append((disc.id, None, "catalog.mymovies_id is null"))
            continue

        try:
            old_intid = int(old_mymovies_id)
        except ValueError:
            not_found.append((disc.id, old_mymovies_id, "mymovies_id not an integer"))
            continue

        # Look up old server: intId → shelf
        if old_intid not in old_map:
            not_found.append((disc.id, old_mymovies_id, f"intId={old_intid} not found on old server"))
            continue
        old_shelf, old_title = old_map[old_intid]

        # Look up new server: shelf → new intId
        if old_shelf not in new_shelf_to_id:
            not_found.append((disc.id, old_mymovies_id, f"shelf={old_shelf} not found on new server"))
            continue
        new_intid, new_title = new_shelf_to_id[old_shelf]

        # Title sanity check
        if old_title != new_title:
            mismatches.append((disc.id, old_shelf, old_title, new_title))
            continue

        # Find catalog row for new intId
        new_cat = session.scalars(
            select(Catalog).where(Catalog.mymovies_id == str(new_intid))
        ).first()
        if new_cat is None:
            not_found.append((disc.id, old_mymovies_id, f"no catalog row with mymovies_id={new_intid}"))
            continue

        if new_cat.id == disc.catalog_id:
            already_correct.append((disc.id, disc.catalog_id, new_title))
            disc_to_new_cat[disc.id] = disc.catalog_id
            continue

        staged.append(StagedUpdate(
            disc_id=disc.id,
            old_catalog_id=disc.catalog_id,
            new_catalog_id=new_cat.id,
            old_title=cat.title,
            new_title=new_title,
            shelf=old_shelf,
        ))
        disc_to_new_cat[disc.id] = new_cat.id

    # For unlinked / not_found discs, their catalog_id doesn't change
    for disc in all_discs:
        if disc.id not in disc_to_new_cat:
            if disc.catalog_id is not None:
                disc_to_new_cat[disc.id] = disc.catalog_id

    # Identify stale rows: catalog rows with mymovies_id NOT in new server
    all_catalog = session.scalars(select(Catalog)).all()
    stale_delete: list = []
    stale_keep: list = []

    for cat in all_catalog:
        if cat.mymovies_id is None:
            continue
        if cat.mymovies_id in new_intid_strs:
            continue
        # This row's mymovies_id is not in the new server — it's stale
        # Check if any disc will still point to it after all remaps
        remaining = [
            d.id for d in all_discs
            if disc_to_new_cat.get(d.id) == cat.id
        ]
        if remaining:
            stale_keep.append((cat, remaining))
        else:
            stale_delete.append(cat)

    return staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep


def apply_remaps(
    session,
    staged: list,
    stale_delete: list,
    logs_dir: Path,
) -> None:
    """Write rollback CSV then apply all changes in one transaction."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    csv_path = logs_dir / f"{ts}_catalog_remap.csv"

    with open(csv_path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["disc_id", "old_catalog_id", "new_catalog_id", "old_title", "new_title", "shelf"])
        for u in staged:
            writer.writerow([u.disc_id, u.old_catalog_id, u.new_catalog_id, u.old_title, u.new_title, u.shelf])

    print(f"Rollback CSV written to: {csv_path}")

    # All-or-nothing transaction
    for u in staged:
        disc = session.get(Disc, u.disc_id)
        disc.catalog_id = u.new_catalog_id

    for cat in stale_delete:
        session.delete(cat)

    session.commit()


def _print_report(staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep, dry_run: bool) -> None:
    mode = "DRY RUN" if dry_run else "APPLY"
    print(f"\n=== Catalogue remap report ({mode}) ===\n")

    print(f"Discs to remap:      {len(staged)}")
    for u in staged:
        print(f"  disc {u.disc_id}: {u.old_title!r} (cat {u.old_catalog_id}) → {u.new_title!r} (cat {u.new_catalog_id}, shelf {u.shelf})")

    print(f"\nAlready correct:     {len(already_correct)}")
    for disc_id, cat_id, title in already_correct:
        print(f"  disc {disc_id}: {title!r} (cat {cat_id}) — no change needed")

    print(f"\nTitle mismatches (skipped): {len(mismatches)}")
    for disc_id, shelf, old_t, new_t in mismatches:
        print(f"  disc {disc_id}: shelf={shelf}, old={old_t!r} ≠ new={new_t!r}")

    print(f"\nNot resolved (skipped): {len(not_found)}")
    for disc_id, mid, reason in not_found:
        print(f"  disc {disc_id} mymovies_id={mid!r}: {reason}")

    print(f"\nDiscs without catalogue link: {len(unlinked)}")
    for disc_id in unlinked:
        print(f"  disc {disc_id}")

    print(f"\nStale catalogue rows to delete: {len(stale_delete)}")
    for cat in stale_delete:
        print(f"  catalog.id={cat.id} mymovies_id={cat.mymovies_id!r} {cat.title!r} shelf={cat.collection_number}")

    print(f"\nStale rows kept (still linked after remap): {len(stale_keep)}")
    for cat, disc_ids in stale_keep:
        print(f"  catalog.id={cat.id} mymovies_id={cat.mymovies_id!r} {cat.title!r} — linked by disc(s): {disc_ids}")

    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Remap disc catalogue links after My Movies server cutover"
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Write changes (default: dry-run only)",
    )
    args = parser.parse_args()

    env = os.environ.get("DISCRIPPER_ENV", "dev")
    cfg = load_config(env)

    print(f"Environment: {env}")
    print("Connecting to My Movies servers…")

    old_map = _fetch_mm_map("mymovies_w2008", cfg)
    new_map = _fetch_mm_map("mymovies", cfg)
    print(f"Old server: {len(old_map)} titles   New server: {len(new_map)} titles")

    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep = \
            compute_remaps(session, old_map, new_map)

        _print_report(staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep, dry_run=not args.apply)

        if args.apply:
            logs_dir = PROJECT_ROOT / "logs"
            apply_remaps(session, staged, stale_delete, logs_dir)
            print(f"Applied: {len(staged)} disc(s) relinked, {len(stale_delete)} stale row(s) deleted.")
        else:
            print("Dry run complete — pass --apply to write changes.")
    finally:
        session.close()


if __name__ == "__main__":
    main()
