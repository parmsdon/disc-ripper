#!/usr/bin/env python3
"""
Generate (or preview) the library hard-link tree from the shell.

Usage:
    DISCRIPPER_ENV=prod python3 scripts/generate_library.py
    DISCRIPPER_ENV=prod python3 scripts/generate_library.py --dry-run

The generator wipes the library tree and rebuilds it from scratch.
Running it repeatedly always converges: stale links (renamed or deleted
discs, changed duplicate suffixes) are removed, newly-complete discs are
added.  Discs with pending encodes are silently skipped and will appear on
the next run once their encodes finish.

With --dry-run no files are written.  The script prints how many links
would be created per section and lists discs that are catalogue-matched or
identified but cannot be linked yet, with the blocking reason.
"""

import argparse
import os
import sys
from pathlib import Path

# Allow running from the repo root or from scripts/
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.config import load_config, get_db_url
from common.library_gen import generate_library


def _progress(step: str, done: int, total: int) -> None:
    if total > 0:
        print(f"  [{done}/{total}] {step}", flush=True)
    else:
        print(f"  {step}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate the library hard-link tree."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Report what would be linked without writing any files.",
    )
    args = parser.parse_args()

    env = os.environ.get("DISCRIPPER_ENV", "dev")
    cfg = load_config(env)
    db_url = get_db_url(cfg)
    datastore_root = cfg["storage"]["datastore_root"]

    if args.dry_run:
        print(f"Dry run ({env}) — scanning database, no files will be written.")
    else:
        print(f"Generating library ({env})…")

    stats = generate_library(
        db_url, datastore_root,
        dry_run=args.dry_run,
        progress_callback=_progress,
    )

    if args.dry_run:
        print()
        print("Would ADD (new library):")
        print(f"  DVD ISO:    {stats['dvd_iso']:4d} discs")
        print(f"  DVD Plex:   {stats['dvd_plex']:4d} discs")
        print(f"  DVD iPhone: {stats['dvd_iphone']:4d} discs")
        print(f"  CD FLAC:    {stats['cd_flac']:4d} tracks")
        print(f"  CD MP3:     {stats['cd_mp3']:4d} tracks")

        stale_files = stats.get("stale_files", [])
        stale_dirs = stats.get("stale_dirs", [])
        total_stale = len(stale_files)
        print()
        if total_stale or stale_dirs:
            print("Would REMOVE (stale since last run):")
            print(f"  DVD ISO:       {stats.get('stale_dvd_iso', 0):4d} file(s)")
            print(f"  DVD Plex:      {stats.get('stale_dvd_plex', 0):4d} file(s)")
            print(f"  DVD iPhone:    {stats.get('stale_dvd_iphone', 0):4d} file(s)")
            print(f"  CD FLAC:       {stats.get('stale_cd_flac', 0):4d} file(s)")
            print(f"  CD MP3:        {stats.get('stale_cd_mp3', 0):4d} file(s)")
            print(f"  Empty dirs:    {len(stale_dirs):4d}")
            if stale_files:
                print()
                print("  Stale files (removed by wipe):")
                for p in stale_files:
                    print(f"    {p}")
            if stale_dirs:
                print()
                print("  Empty dirs (would not be recreated):")
                for d in stale_dirs:
                    print(f"    {d}")
        else:
            print("Would REMOVE: nothing — library is already up to date.")

        skipped = stats.get("skipped", [])
        if skipped:
            print()
            print(f"Skipped ({len(skipped)} disc{'s' if len(skipped) != 1 else ''} — in catalogue/identified but not ready):")
            for s in sorted(skipped, key=lambda x: (x["type"], x["title"].lower())):
                print(f"  [{s['type'].upper():3}] disc {s['disc_id']:4d}  {s['title']}")
                print(f"               → {s['reason']}")
        else:
            print()
            print("No skipped discs — all catalogue-matched/identified discs are linkable.")

        total = stats["total_discs"]
        print()
        print(f"Ready: {total} disc(s)  |  Stale: {total_stale} file(s)  |  Scan time: {stats['duration_seconds']}s")

    else:
        print()
        print("Done.")
        print(f"  DVD ISO:            {stats['dvd_iso']}")
        print(f"  DVD Plex:           {stats['dvd_plex']}")
        print(f"  DVD iPhone:         {stats['dvd_iphone']}")
        print(f"  CD FLAC tracks:     {stats['cd_flac']}")
        print(f"  CD MP3 tracks:      {stats['cd_mp3']}")
        print(f"  CD albums w/cover:  {stats['cd_albums_with_cover']}")
        print(f"  CD albums no cover: {stats['cd_albums_no_cover']}")
        print(f"  CD tracks total:    {stats['cd_tracks_total']}")
        print(f"  Files updated:      {stats['cd_files_updated']}")
        print(f"  Errors:             {stats['errors']}")
        print(f"  Duration:           {stats['duration_seconds']}s")

        if stats["errors"] > 0:
            sys.exit(1)


if __name__ == "__main__":
    main()
