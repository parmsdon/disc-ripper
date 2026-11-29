"""
Full wipe of disc-related test data, for repeated end-to-end testing
cycles without manually clearing the DB and datastore by hand.

DEV-ONLY (same hard env gate as clean_dev_test_data.py - this is far more
destructive, since it removes ALL discs/jobs/tracks/candidates, not just
identified duplicates).

Deletes every disc-related row from the DB (in FK order), all rip log
events, and all encoded/ripped files from the datastore. Resets library
and encoder status settings to their defaults.

Does NOT touch: drives, physical_drives, encode_profiles, settings
(other than the four reset below), catalog (My Movies data).

Usage:
    DISCRIPPER_ENV=dev python3 scripts/reset_dev_data.py
"""

import os
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine, delete, func, select, update
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url, get_store_path, load_config
from common.models import (
    Catalog, CDTrack, Disc, EncodeJob, LookupCandidate,
    RipJob, RipLogEvent, Setting,
)


def _return_imported_isos(session, raw_root: Path, legacy_dir: Path) -> int:
    """Move ISOs for imported discs from dvd_store/raw/<id>/ back to dvd_store/legacy/.

    Returns the number of ISOs successfully returned.
    """
    imported_discs = session.scalars(
        select(Disc).where(Disc.imported == True)
    ).all()

    returned = 0
    for disc in imported_discs:
        if not disc.imported_filename:
            print(f"  Warning: disc {disc.id} has imported=true but no imported_filename — skipping")
            continue

        disc_raw_dir = raw_root / str(disc.id)
        isos = sorted(disc_raw_dir.glob("*.iso")) if disc_raw_dir.is_dir() else []
        if not isos:
            print(f"  Warning: no ISO found for disc {disc.id} ({disc.imported_filename}) — skipping")
            continue

        iso_src = isos[0]
        dest = legacy_dir / disc.imported_filename
        if dest.exists():
            print(f"  Warning: {disc.imported_filename} already exists in legacy/ — leaving disc {disc.id} in place")
            continue

        legacy_dir.mkdir(parents=True, exist_ok=True)
        os.rename(iso_src, dest)
        returned += 1

    return returned

_SETTINGS_TO_RESET = {
    "library_last_generated": "",
    "library_last_stats": "",
    "encoder_service_status": "stopped",
    "encoder_service_heartbeat": "",
}


def _clear_dir_contents(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    for entry in directory.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    return True


def _remove_dir(directory: Path) -> bool:
    if not directory.exists():
        return False
    shutil.rmtree(directory)
    return True


def main(env: str) -> None:
    if env != "dev":
        print(f"Refusing to run against env={env!r} - this script is dev-only.")
        sys.exit(1)

    cfg = load_config(env)
    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()

    disc_count = session.scalar(select(func.count()).select_from(Disc))
    imported_count = session.scalar(
        select(func.count()).select_from(Disc).where(Disc.imported == True)
    )
    rip_job_count = session.scalar(select(func.count()).select_from(RipJob))
    encode_job_count = session.scalar(select(func.count()).select_from(EncodeJob))
    lookup_candidate_count = session.scalar(select(func.count()).select_from(LookupCandidate))
    cd_track_count = session.scalar(select(func.count()).select_from(CDTrack))
    log_event_count = session.scalar(select(func.count()).select_from(RipLogEvent))
    catalog_count = session.scalar(select(func.count()).select_from(Catalog))

    datastore_root = Path(cfg["storage"]["datastore_root"])
    raw_dir = get_store_path(cfg, "dvd_store", "raw")
    legacy_dir = get_store_path(cfg, "dvd_store", "legacy")

    clear_dirs = [
        raw_dir,
        get_store_path(cfg, "dvd_store", "extract"),
        get_store_path(cfg, "dvd_store", "plex"),
        get_store_path(cfg, "dvd_store", "iphone"),
        get_store_path(cfg, "cd_store", "raw"),
        get_store_path(cfg, "cd_store", "flac"),
        get_store_path(cfg, "cd_store", "mp3_320"),
        get_store_path(cfg, "cd_store", "covers"),
    ]
    library_dir = datastore_root / "library"

    print("Will delete from DB:")
    print(f"  - All discs and associated records ({disc_count} disc(s), "
          f"{rip_job_count} rip job(s), {encode_job_count} encode job(s), "
          f"{lookup_candidate_count} candidate(s), {cd_track_count} CD track(s))")
    print(f"  - All rip log events ({log_event_count})")
    print("Will clear filesystem:")
    print(f"  - Return {imported_count} imported ISO(s) to dvd_store/legacy/ (preserved)")
    print("  - dvd_store/raw/, extract/, plex/, iphone/")
    print("  - cd_store/raw/, flac/, mp3_320/, covers/")
    print("  - library/ section folders (contents cleared; folders kept for Samba/Plex mounts)")
    print("Will reset settings: library_last_generated, library_last_stats, "
          "encoder_service_status, encoder_service_heartbeat")
    print("Will NOT touch:")
    print("  - drives, physical_drives, settings (other than above), encode_profiles")
    print(f"  - My Movies catalog ({catalog_count} entries)")

    confirmation = input("\nType 'yes' to proceed: ").strip()
    if confirmation != "yes":
        print("Aborted - no changes made.")
        return

    # Return imported ISOs to legacy/ before clearing raw/.
    returned_count = _return_imported_isos(session, raw_dir, legacy_dir)
    print(f"Returned {returned_count} of {imported_count} imported ISO(s) to dvd_store/legacy/.")

    # Explicit FK-ordered bulk DELETEs. The DB FK constraints are all NO
    # ACTION (not CASCADE), so children must be deleted before parents.
    session.execute(delete(EncodeJob))
    session.execute(delete(RipLogEvent))
    session.execute(delete(RipJob))
    session.execute(delete(LookupCandidate))
    session.execute(delete(CDTrack))
    session.execute(delete(Disc))

    for key, value in _SETTINGS_TO_RESET.items():
        row = session.get(Setting, key)
        if row:
            row.value = value
        # If the row doesn't exist yet, leave it absent (the app treats missing = default).

    session.commit()
    print(f"Deleted {disc_count} disc(s), {rip_job_count} rip job(s), "
          f"{encode_job_count} encode job(s), {lookup_candidate_count} candidate(s), "
          f"{cd_track_count} CD track(s), {log_event_count} log event(s). "
          f"Returned {returned_count} imported ISO(s) to legacy/.")

    for directory in clear_dirs:
        if _clear_dir_contents(directory):
            print(f"Cleared {directory}")
        else:
            print(f"Skipped (not found): {directory}")

    # Never remove the library root or its section folders — Samba and Plex
    # containers bind-mount them; deleting and recreating a mount point leaves
    # the container attached to the old inode.  Empty only the contents.
    _LIBRARY_SECTIONS = [
        library_dir / "dvd" / "iso",
        library_dir / "dvd" / "plex",
        library_dir / "dvd" / "iphone",
        library_dir / "cd" / "flac",
        library_dir / "cd" / "mp3",
    ]
    for section in _LIBRARY_SECTIONS:
        if _clear_dir_contents(section):
            print(f"Cleared {section}")
        else:
            print(f"Skipped (not found): {section}")

    print("Done.")


if __name__ == "__main__":
    _env = os.environ.get("DISCRIPPER_ENV")
    if _env != "dev":
        print(
            f"DISCRIPPER_ENV must be exactly 'dev' to run this script "
            f"(got: {_env!r}). Set DISCRIPPER_ENV=dev to proceed. No override is available."
        )
        sys.exit(1)
    main(_env)
