"""
Library hard-link tree generation.

Shared by the Flask API (api/routes/library.py runs it in a background
thread) and the CLI script (scripts/generate_library.py).

Each run wipes the library tree and rebuilds it from scratch.  This is
intentional: stale links (disc deleted, duplicate primary/secondary
reassigned, disc renamed) disappear automatically, and newly-complete
discs are added.  Re-running always converges to the correct state.

Only catalog-matched DVDs and identified CDs with ALL encode jobs done
appear in the output.  Discs still ripping or with encodes pending are
skipped (they will be picked up on the next run).
"""

import errno
import logging
import os
import shutil
import time
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.catalog_dups import load_dup_roles
from common.cd_tagger import fetch_cover, tag_flac, tag_mp3
from common.models import (
    Catalog, CDTrack, Disc, DiscStatus, DiscType, EncodeJob, EncodeProfile,
    JobStatus,
)

import re

log = logging.getLogger(__name__)

_REMAINING_INVALID = re.compile(r'[/\\|?*<>"]')

_HAS_ISO_STATUSES = [DiscStatus.ripped, DiscStatus.encoding, DiscStatus.done]


def _sanitize(name: str) -> str:
    name = name.replace(": ", " - ").replace(":", "-")
    return _REMAINING_INVALID.sub("_", name).strip()


def generate_library(
    db_url: str,
    datastore_root: str,
    *,
    dry_run: bool = False,
    progress_callback=None,
) -> dict:
    """
    Build (or preview with dry_run=True) the library hard-link tree.

    progress_callback: optional callable(step: str, done: int, total: int)
        Called at key points so callers can report progress.  The Flask API
        uses it to write heartbeat rows; the CLI uses it to print.

    Returns a stats dict:
        dvd_iso, dvd_plex, dvd_iphone,
        cd_flac, cd_mp3, cd_albums_with_cover, cd_albums_no_cover,
        cd_tracks_total, cd_files_updated,
        errors, duration_seconds, total_discs

    When dry_run=True the dict also contains:
        skipped: list of {disc_id, type, title, reason}
            — catalogue-matched or identified discs that ARE ripped but
              cannot be linked yet (pending encodes, missing source file, …)
    """
    def _progress(step: str, done: int, total: int) -> None:
        if progress_callback is not None:
            try:
                progress_callback(step, done, total)
            except Exception:
                pass

    store_root = Path(datastore_root)
    library_root = store_root / "library"
    covers_dir = store_root / "cd_store" / "covers"
    t_start = time.monotonic()

    stats: dict = {
        "dvd_iso": 0, "dvd_plex": 0, "dvd_iphone": 0,
        "cd_flac": 0, "cd_mp3": 0,
        "cd_albums_with_cover": 0, "cd_albums_no_cover": 0,
        "cd_tracks_total": 0, "cd_files_updated": 0,
        "errors": 0, "duration_seconds": 0.0, "total_discs": 0,
    }
    skipped: list[dict] = []
    # Paths that would be created (relative to library_root); built only in dry_run mode.
    would_create: set[Path] = set()

    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)

    # ── Wipe and recreate library tree ─────────────────────────────────────────
    # IMPORTANT: never rmtree/recreate the section folders themselves.
    # Samba and Plex containers bind-mount library/ and its section subdirs;
    # deleting and recreating a mount point leaves the container on the old inode.
    # Instead: empty each section folder (remove files and per-title subfolders
    # inside it) and create the folders if they don't exist yet.
    _SECTION_DIRS = [
        library_root / "dvd" / "iso",
        library_root / "dvd" / "plex",
        library_root / "dvd" / "iphone",
        library_root / "cd" / "flac",
        library_root / "cd" / "mp3",
    ]
    if not dry_run:
        _progress("Wiping library tree", 0, 0)
        for subdir in _SECTION_DIRS:
            subdir.mkdir(parents=True, exist_ok=True)
            for entry in subdir.iterdir():
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()

    # ── Load profiles and select qualifying discs ──────────────────────────────
    _progress("Scanning discs", 0, 0)
    with Session() as s:
        dvd_profs = {
            p.name: (p.id, p.output_folder)
            for p in s.scalars(
                select(EncodeProfile).where(
                    EncodeProfile.media_type == "dvd",
                    EncodeProfile.enabled == True,  # noqa: E712
                )
            ).all()
        }
        all_dvd_pids = {v[0] for v in dvd_profs.values()}
        plex_prof = dvd_profs.get("DVD Plex")
        iphone_prof = dvd_profs.get("DVD iPhone")

        cd_profs = {
            p.name: (p.id, p.output_folder)
            for p in s.scalars(
                select(EncodeProfile).where(
                    EncodeProfile.media_type == "cd",
                    EncodeProfile.enabled == True,  # noqa: E712
                )
            ).all()
        }
        all_cd_pids = {v[0] for v in cd_profs.values()}
        flac_prof = cd_profs.get("CD FLAC")
        mp3_prof = cd_profs.get("CD MP3 320")

        dup_roles = load_dup_roles(s)

        # ── DVD disc selection ─────────────────────────────────────────────────
        dvd_disc_ids: list[int] = []
        for disc in s.scalars(
            select(Disc).where(
                Disc.type == DiscType.dvd,
                Disc.catalog_id.isnot(None),
                Disc.status.in_(_HAS_ISO_STATUSES),
            )
        ).all():
            encode_jobs = s.scalars(
                select(EncodeJob).where(EncodeJob.disc_id == disc.id)
            ).all()
            done_pids = {j.profile_id for j in encode_jobs if j.status == JobStatus.done}

            if all_dvd_pids.issubset(done_pids):
                dvd_disc_ids.append(disc.id)
                if dry_run:
                    catalog = s.get(Catalog, disc.catalog_id)
                    if catalog:
                        year_part = f" ({catalog.year})" if catalog.year else ""
                        dr = dup_roles.get(catalog.id)
                        link_name = _sanitize(
                            f"{catalog.title}{year_part} [{dr.link_suffix}]"
                            if dr and dr.link_suffix
                            else f"{catalog.title}{year_part}"
                        )
                        raw_dir = store_root / "dvd_store" / "raw" / str(disc.id)
                        if raw_dir.exists() and any(raw_dir.glob("*.iso")):
                            would_create.add(Path("dvd/iso") / f"{link_name}.iso")
                        for prof_name, section in [("DVD Plex", "plex"), ("DVD iPhone", "iphone")]:
                            prof = dvd_profs.get(prof_name)
                            if prof:
                                job = next(
                                    (j for j in encode_jobs
                                     if j.profile_id == prof[0] and j.status == JobStatus.done),
                                    None,
                                )
                                if job and job.output_path:
                                    ext = Path(job.output_path).suffix or ".mp4"
                                    would_create.add(Path("dvd") / section / f"{link_name}{ext}")
            elif dry_run:
                pending_map = {
                    j.profile_id: j.status for j in encode_jobs
                    if j.status in (JobStatus.queued, JobStatus.running)
                }
                missing_pids = all_dvd_pids - done_pids
                parts = []
                for prof_name, (pid, _) in sorted(dvd_profs.items()):
                    if pid in missing_pids:
                        st = pending_map.get(pid)
                        parts.append(f"{prof_name} ({st.value if st else 'not started'})")
                reason = ("pending encodes: " + ", ".join(parts)) if parts else "no qualifying encode profiles"
                # Also flag missing ISO
                raw_dir = store_root / "dvd_store" / "raw" / str(disc.id)
                if not any(raw_dir.glob("*.iso")) if raw_dir.exists() else True:
                    reason = "no ISO file on disk"
                catalog = s.get(Catalog, disc.catalog_id)
                title = catalog.title if catalog else f"disc_{disc.id}"
                skipped.append({
                    "disc_id": disc.id, "type": "dvd",
                    "title": title, "reason": reason,
                })

        # ── CD disc selection ──────────────────────────────────────────────────
        cd_disc_ids: list[int] = []
        cd_total_tracks = 0
        for disc in s.scalars(
            select(Disc).where(
                Disc.type == DiscType.cd,
                Disc.album_title.isnot(None),
                Disc.status.in_(_HAS_ISO_STATUSES),
            )
        ).all():
            trackable = [t for t in disc.tracks if t.wav_filename is not None]
            if not trackable:
                if dry_run:
                    skipped.append({
                        "disc_id": disc.id, "type": "cd",
                        "title": disc.album_title or f"disc_{disc.id}",
                        "reason": "no WAV tracks recorded",
                    })
                continue

            encode_jobs = s.scalars(
                select(EncodeJob).where(EncodeJob.disc_id == disc.id)
            ).all()
            done_combos = {
                (j.track_id, j.profile_id)
                for j in encode_jobs if j.status == JobStatus.done
            }

            if all((t.id, pid) in done_combos for t in trackable for pid in all_cd_pids):
                cd_disc_ids.append(disc.id)
                cd_total_tracks += len(trackable)
                if dry_run:
                    artist_raw = disc.album_artist or ""
                    artist_folder = _sanitize(
                        "Various" if "various" in artist_raw.lower()
                        else (artist_raw or "Unknown Artist")
                    )
                    album_folder = _sanitize(disc.album_title)
                    is_various = artist_folder == "Various"
                    for track in trackable:
                        track_stem = f"track{track.track_number:02d}"
                        prefix = f"{track.track_number:02d}"
                        track_name = (
                            f"{prefix} - {_sanitize(track.title or 'Unknown')} [{_sanitize(track.artist or '')}]"
                            if is_various
                            else f"{prefix} - {_sanitize(track.title or 'Unknown')}"
                        )
                        if flac_prof:
                            if (store_root / flac_prof[1] / str(disc.id) / f"{track_stem}.flac").exists():
                                would_create.add(
                                    Path("cd/flac") / artist_folder / album_folder / f"{track_name}.flac"
                                )
                        if mp3_prof:
                            if (store_root / mp3_prof[1] / str(disc.id) / f"{track_stem}.mp3").exists():
                                would_create.add(
                                    Path("cd/mp3") / artist_folder / album_folder / f"{track_name}.mp3"
                                )
                    # cover.jpg — only if already cached (don't download in dry_run)
                    if (covers_dir / f"{disc.id}.jpg").exists():
                        for section in ("flac", "mp3"):
                            would_create.add(
                                Path("cd") / section / artist_folder / album_folder / "cover.jpg"
                            )
            elif dry_run:
                pending_map = {
                    j.profile_id: j.status for j in encode_jobs
                    if j.status in (JobStatus.queued, JobStatus.running)
                }
                missing_pids = {
                    pid for t in trackable for pid in all_cd_pids
                    if (t.id, pid) not in done_combos
                }
                parts = []
                for prof_name, (pid, _) in sorted(cd_profs.items()):
                    if pid in missing_pids:
                        st = pending_map.get(pid)
                        parts.append(f"{prof_name} ({st.value if st else 'not started'})")
                reason = ("pending encodes: " + ", ".join(parts)) if parts else "no qualifying encode profiles"
                skipped.append({
                    "disc_id": disc.id, "type": "cd",
                    "title": disc.album_title or f"disc_{disc.id}",
                    "reason": reason,
                })

    total_discs = len(dvd_disc_ids) + len(cd_disc_ids)
    stats["total_discs"] = total_discs
    if dry_run:
        # Section counts: DB-only totals, independent of filesystem/NFS access
        stats["dvd_iso"] = len(dvd_disc_ids)
        stats["dvd_plex"] = len(dvd_disc_ids) if plex_prof else 0
        stats["dvd_iphone"] = len(dvd_disc_ids) if iphone_prof else 0
        stats["cd_flac"] = cd_total_tracks if flac_prof else 0
        stats["cd_mp3"] = cd_total_tracks if mp3_prof else 0
        # ── Scan existing library tree for stale entries ───────────────────────
        stale_files: list[str] = []
        stale_dirs: list[str] = []
        if library_root.exists():
            for f in sorted(library_root.rglob("*")):
                if f.is_file():
                    rel = f.relative_to(library_root)
                    if rel not in would_create:
                        stale_files.append(str(rel))
            # CD album dirs that would be empty after wipe-rebuild
            for section in ("flac", "mp3"):
                sec_dir = library_root / "cd" / section
                if not sec_dir.exists():
                    continue
                for artist_dir in sorted(sec_dir.iterdir()):
                    if not artist_dir.is_dir():
                        continue
                    for album_dir in sorted(artist_dir.iterdir()):
                        if not album_dir.is_dir():
                            continue
                        rel_parts = album_dir.relative_to(library_root).parts
                        if not any(p.parts[: len(rel_parts)] == rel_parts for p in would_create):
                            stale_dirs.append(str(album_dir.relative_to(library_root)))

        def _stale_count(prefix_parts: tuple) -> int:
            return sum(
                1 for p in stale_files
                if Path(p).parts[: len(prefix_parts)] == prefix_parts
            )

        stats["stale_dvd_iso"] = _stale_count(("dvd", "iso"))
        stats["stale_dvd_plex"] = _stale_count(("dvd", "plex"))
        stats["stale_dvd_iphone"] = _stale_count(("dvd", "iphone"))
        stats["stale_cd_flac"] = _stale_count(("cd", "flac"))
        stats["stale_cd_mp3"] = _stale_count(("cd", "mp3"))
        stats["stale_files"] = stale_files
        stats["stale_dirs"] = stale_dirs
        stats["skipped"] = skipped
        stats["duration_seconds"] = round(time.monotonic() - t_start, 2)
        return stats

    disc_count = 0
    _progress("Scanning discs", 0, total_discs)

    # ── DVD hard links ─────────────────────────────────────────────────────────
    for disc_id in dvd_disc_ids:
        with Session() as s:
            disc = s.get(Disc, disc_id)
            if disc is None:
                continue
            catalog = s.get(Catalog, disc.catalog_id)
            if catalog is None:
                continue

            disc_count += 1
            _progress(f"DVD {disc_count}/{total_discs}: {catalog.title}", disc_count, total_discs)

            year_part = f" ({catalog.year})" if catalog.year else ""
            dr = dup_roles.get(catalog.id)
            if dr and dr.link_suffix:
                link_name = _sanitize(f"{catalog.title}{year_part} [{dr.link_suffix}]")
            else:
                link_name = _sanitize(f"{catalog.title}{year_part}")

            raw_dir = store_root / "dvd_store" / "raw" / str(disc.id)
            iso_candidates = sorted(raw_dir.glob("*.iso")) if raw_dir.exists() else []
            if iso_candidates:
                iso_path = iso_candidates[0]
                dest = library_root / "dvd" / "iso" / f"{link_name}.iso"
                try:
                    os.link(iso_path, dest)
                    stats["dvd_iso"] += 1
                except OSError as e:
                    log.error("Hard link failed %s: %s%s", dest.name, e,
                              " (cross-device)" if e.errno == errno.EXDEV else "")
                    stats["errors"] += 1

            if plex_prof:
                plex_job = s.scalars(
                    select(EncodeJob).where(
                        EncodeJob.disc_id == disc.id,
                        EncodeJob.profile_id == plex_prof[0],
                        EncodeJob.status == JobStatus.done,
                    )
                ).first()
                if plex_job and plex_job.output_path:
                    plex_path = Path(plex_job.output_path)
                    ext = plex_path.suffix or ".mp4"
                    dest = library_root / "dvd" / "plex" / f"{link_name}{ext}"
                    try:
                        os.link(plex_path, dest)
                        stats["dvd_plex"] += 1
                    except OSError as e:
                        log.error("Hard link failed %s: %s%s", dest.name, e,
                                  " (cross-device)" if e.errno == errno.EXDEV else "")
                        stats["errors"] += 1

            if iphone_prof:
                iphone_job = s.scalars(
                    select(EncodeJob).where(
                        EncodeJob.disc_id == disc.id,
                        EncodeJob.profile_id == iphone_prof[0],
                        EncodeJob.status == JobStatus.done,
                    )
                ).first()
                if iphone_job and iphone_job.output_path:
                    iphone_path = Path(iphone_job.output_path)
                    ext = iphone_path.suffix or ".mp4"
                    dest = library_root / "dvd" / "iphone" / f"{link_name}{ext}"
                    try:
                        os.link(iphone_path, dest)
                        stats["dvd_iphone"] += 1
                    except OSError as e:
                        log.error("Hard link failed %s: %s%s", dest.name, e,
                                  " (cross-device)" if e.errno == errno.EXDEV else "")
                        stats["errors"] += 1

    # ── CD hard links + tagging ────────────────────────────────────────────────
    for disc_id in cd_disc_ids:
        with Session() as s:
            disc = s.get(Disc, disc_id)
            if disc is None:
                continue

            tracks = sorted(disc.tracks, key=lambda t: t.track_number)
            trackable = [t for t in tracks if t.wav_filename is not None]
            if not trackable:
                continue

            disc_count += 1
            _progress(f"CD {disc_count}/{total_discs}: {disc.album_title}", disc_count, total_discs)

            artist_raw = disc.album_artist or ""
            if "various" in artist_raw.lower():
                artist_folder = _sanitize("Various")
            else:
                artist_folder = _sanitize(artist_raw or "Unknown Artist")
            album_folder = _sanitize(disc.album_title)
            is_various = artist_folder == "Various"
            track_total = len(trackable)

            selected_cand = next((c for c in disc.lookup_candidates if c.selected), None)
            year = None
            if selected_cand and selected_cand.candidate_data:
                year = selected_cand.candidate_data.get("year")

            cover_data = None
            cover_path = covers_dir / f"{disc.id}.jpg"
            if cover_path.exists():
                cover_data = cover_path.read_bytes()
            elif disc.mb_release_id:
                cover_data = fetch_cover(disc.id, disc.mb_release_id, covers_dir)
            if cover_data is None:
                stats["cd_albums_no_cover"] += 1
            else:
                stats["cd_albums_with_cover"] += 1

            for track in trackable:
                track_artist = track.artist if is_various else (disc.album_artist or "")
                tag_dict = {
                    "title": track.title or "",
                    "artist": track_artist or "",
                    "album": disc.album_title or "",
                    "albumartist": disc.album_artist or "",
                    "tracknumber": track.track_number,
                    "tracktotal": track_total,
                    "discnumber": disc.mb_medium_position,
                    "disctotal": disc.mb_medium_count,
                    "year": year,
                }

                prefix = f"{track.track_number:02d}"
                if is_various:
                    track_name = f"{prefix} - {_sanitize(track.title or 'Unknown')} [{_sanitize(track.artist or '')}]"
                else:
                    track_name = f"{prefix} - {_sanitize(track.title or 'Unknown')}"
                track_stem = f"track{track.track_number:02d}"

                if flac_prof:
                    flac_src = store_root / flac_prof[1] / str(disc.id) / f"{track_stem}.flac"
                    if flac_src.exists():
                        stats["cd_tracks_total"] += 1
                        try:
                            if tag_flac(flac_src, tag_dict, cover_data):
                                stats["cd_files_updated"] += 1
                        except Exception as e:
                            log.warning("FLAC tag error disc=%s track=%s: %s", disc.id, track.track_number, e)
                            stats["errors"] += 1
                    dest = library_root / "cd" / "flac" / artist_folder / album_folder / f"{track_name}.flac"
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        os.link(flac_src, dest)
                        stats["cd_flac"] += 1
                    except OSError as e:
                        log.error("Hard link failed %s: %s%s", dest.name, e,
                                  " (cross-device)" if e.errno == errno.EXDEV else "")
                        stats["errors"] += 1

                if mp3_prof:
                    mp3_src = store_root / mp3_prof[1] / str(disc.id) / f"{track_stem}.mp3"
                    if mp3_src.exists():
                        stats["cd_tracks_total"] += 1
                        try:
                            if tag_mp3(mp3_src, tag_dict, cover_data):
                                stats["cd_files_updated"] += 1
                        except Exception as e:
                            log.warning("MP3 tag error disc=%s track=%s: %s", disc.id, track.track_number, e)
                            stats["errors"] += 1
                    dest = library_root / "cd" / "mp3" / artist_folder / album_folder / f"{track_name}.mp3"
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        os.link(mp3_src, dest)
                        stats["cd_mp3"] += 1
                    except OSError as e:
                        log.error("Hard link failed %s: %s%s", dest.name, e,
                                  " (cross-device)" if e.errno == errno.EXDEV else "")
                        stats["errors"] += 1

            if cover_data is not None:
                cover_src = covers_dir / f"{disc.id}.jpg"
                for view in ("flac", "mp3"):
                    cover_dest = (
                        library_root / "cd" / view / artist_folder / album_folder / "cover.jpg"
                    )
                    try:
                        cover_dest.parent.mkdir(parents=True, exist_ok=True)
                        if not cover_dest.exists():
                            os.link(cover_src, cover_dest)
                    except OSError as e:
                        log.error("Hard link failed %s: %s%s", cover_dest.name, e,
                                  " (cross-device)" if e.errno == errno.EXDEV else "")
                        stats["errors"] += 1

    stats["duration_seconds"] = round(time.monotonic() - t_start, 2)
    return stats
