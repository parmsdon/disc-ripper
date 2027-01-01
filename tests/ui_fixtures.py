"""
UI regression test fixture data.

seed_ui_fixtures(engine) -> dict:
    Inserts a representative cross-section of data into discripper_test so
    every UI page has non-trivial, stable content to screenshot.
    Returns a dict of inserted IDs for use by cleanup_ui_fixtures.

cleanup_ui_fixtures(engine, ids) -> None:
    Deletes all rows inserted by seed_ui_fixtures and restores any drives that
    were deactivated for isolation.

Isolation: existing active drives with env='test' are set to active=False for
the duration of the UI session so they don't appear alongside the UI fixture
drives.  They are restored in cleanup.

The seeded data covers every visible state in the UI:
  Drives:    idle, Reading, Ripping dvd/mkv/cd, Clean, Dirty, Failed, Not ripped, tray open
  Catalogue: matched, unmatched, unripped rows; every quality pill
  Identification queue: confirmed DVDs needing catalog, unconfirmed DVD, failed DVD,
                        CDs with found/not_found/pending lookups
  CD:        identified, unidentified, mb_found, mb_not_found, mb_pending, mb_error
  Encodes:   queued, running, error, superseded, done
  RipJobs:   historical outcomes for Drive Health stats

FROZEN_NOW is the timestamp all relative dates are anchored to.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from common.models import (
    Catalog, CDTrack, Disc, DiscStatus, DiscType, Drive, EncodeJob,
    EncodeProfile, JobStatus, LookupCandidate, PhysicalDrive, RescueFile, RescueRun, RipJob,
)

# 2026-12-05T12:00:00 UTC  (matches browser-side FROZEN_TS_MS = 1796472000000)
FROZEN_NOW = datetime(2026, 12, 5, 12, 0, 0)


def _ago(**kw):
    return FROZEN_NOW - timedelta(**kw)


def seed_ui_fixtures(engine) -> dict:
    Sess = sessionmaker(bind=engine)
    s = Sess()

    ids = {
        "physical_drives": [],
        "drives": [],
        "discs": [],
        "rip_jobs": [],
        "catalog": [],
        "encode_jobs": [],
        "cd_tracks": [],
        "lookup_candidates": [],
        "rescue_runs": [],
        "rescue_files": [],
        "deactivated_drive_ids": [],   # restored in cleanup
    }

    # ------------------------------------------------------------------
    # Isolate: deactivate existing test drives so they don't appear
    # alongside the UI fixture drives in the Drive Status screenshot.
    # ------------------------------------------------------------------
    existing_drives = s.scalars(
        select(Drive).where(Drive.env == "test", Drive.active.is_(True))
    ).all()
    for drv in existing_drives:
        drv.active = False
        ids["deactivated_drive_ids"].append(drv.id)
    s.flush()

    # ------------------------------------------------------------------
    # Encode profiles (need IDs for encode jobs)
    # ------------------------------------------------------------------
    dvd_profile = s.scalar(
        select(EncodeProfile)
        .where(EncodeProfile.media_type == "dvd", EncodeProfile.enabled.is_(True))
        .order_by(EncodeProfile.id)
    )
    cd_profile = s.scalar(
        select(EncodeProfile)
        .where(EncodeProfile.media_type == "cd", EncodeProfile.enabled.is_(True))
        .order_by(EncodeProfile.id)
    )

    # ------------------------------------------------------------------
    # PhysicalDrive rows (for region display)
    # ------------------------------------------------------------------
    def _phys(region, known=True, suffix="", drive_model=None):
        pd = PhysicalDrive(
            hardware_id=f"ui-test-hw-{region}-{known}{suffix}",
            region=region,
            region_known=known,
            drive_model=drive_model,
        )
        s.add(pd)
        s.flush()
        ids["physical_drives"].append(pd.id)
        return pd

    phys_known = _phys("2", known=True, drive_model="ASUS DRW-24D5MT")
    phys_unknown = _phys(None, known=False, suffix="-unk")

    # ------------------------------------------------------------------
    # Drive factory — labels are "Drive N" (state is in the data)
    # ------------------------------------------------------------------
    def _drive(label, media_present=False, tray_open=False, phys=None, pending_action=None):
        d = Drive(
            device_path=f"/dev/ui_sr{len(ids['drives'])}",
            env="test",
            label=label,
            active=True,
            physical_drive_id=phys.id if phys else None,
            media_present=media_present,
            tray_open=tray_open,
            pending_action=pending_action,
        )
        s.add(d)
        s.flush()
        ids["drives"].append(d.id)
        return d

    # ------------------------------------------------------------------
    # Disc factory
    # ------------------------------------------------------------------
    def _disc(drive, disc_type, status, temp_name=None, name_confirmed=False,
              rip_quality=None, rip_method=None, rip_reason=None,
              error_message=None, catalog=None, album_title=None,
              album_artist=None, mb_lookup_status=None, volume_label=None,
              disc_fingerprint=None, imported=False):
        created = _ago(hours=2)
        ripped = _ago(minutes=30) if status in (
            DiscStatus.ripped, DiscStatus.encoding, DiscStatus.done,
            DiscStatus.error, DiscStatus.cancelled, DiscStatus.protected,
        ) else None
        d = Disc(
            type=disc_type,
            status=status,
            drive_id=drive.id if drive else None,
            catalog_id=catalog.id if catalog else None,
            created_at=created,
            ripped_at=ripped,
            rip_quality=rip_quality,
            rip_method=rip_method,
            rip_reason=rip_reason,
            temp_name=temp_name,
            name_confirmed=name_confirmed,
            error_message=error_message,
            album_title=album_title,
            album_artist=album_artist,
            mb_lookup_status=mb_lookup_status,
            volume_label=volume_label or (temp_name.upper().replace(" ", "_") if temp_name else None),
            disc_fingerprint=disc_fingerprint,
            imported=imported,
        )
        s.add(d)
        s.flush()
        ids["discs"].append(d.id)
        return d

    # ------------------------------------------------------------------
    # RipJob factory
    # ------------------------------------------------------------------
    def _rip_job(disc, drive, status, progress_percent=None, progress_stage=None,
                 outcome=None, dvdbackup_outcome=None, makemkv_outcome=None,
                 dvdbackup_seconds=None, makemkv_seconds=None,
                 iso_size_bytes=None, completed_at=None,
                 unreadable_bytes=None, main_title_unreadable_bytes=None):
        rj = RipJob(
            disc_id=disc.id if disc else None,
            drive_id=drive.id if drive else None,
            status=status,
            created_at=_ago(hours=1),
            started_at=_ago(minutes=50) if status == JobStatus.running else None,
            completed_at=completed_at,
            progress_percent=progress_percent,
            progress_stage=progress_stage,
            outcome=outcome,
            dvdbackup_outcome=dvdbackup_outcome,
            makemkv_outcome=makemkv_outcome,
            dvdbackup_seconds=dvdbackup_seconds,
            makemkv_seconds=makemkv_seconds,
            iso_size_bytes=iso_size_bytes,
            unreadable_bytes=unreadable_bytes,
            main_title_unreadable_bytes=main_title_unreadable_bytes,
        )
        s.add(rj)
        s.flush()
        ids["rip_jobs"].append(rj.id)
        return rj

    # ------------------------------------------------------------------
    # Drive 1 — idle, region known, no disc
    # ------------------------------------------------------------------
    d1 = _drive("Drive 1", media_present=False, phys=phys_known)

    # ------------------------------------------------------------------
    # Drive 2 — Reading (queued disc, region known)
    # ------------------------------------------------------------------
    d2 = _drive("Drive 2", media_present=True, phys=phys_known)
    disc_reading = _disc(d2, DiscType.dvd, DiscStatus.queued,
                         volume_label="DISC_READING")
    _rip_job(disc_reading, d2, JobStatus.queued)

    # ------------------------------------------------------------------
    # Drive 3 — Ripping DVD via dvdbackup, 45%
    # ------------------------------------------------------------------
    d3 = _drive("Drive 3", media_present=True, phys=phys_known)
    disc_rip_dvd = _disc(d3, DiscType.dvd, DiscStatus.ripping,
                         rip_method="dvdbackup", volume_label="GLADIATOR_SE")
    _rip_job(disc_rip_dvd, d3, JobStatus.running,
             progress_percent=45, progress_stage="Copying Title, part 2/4")

    # ------------------------------------------------------------------
    # Drive 4 — Ripping via MakeMKV fallback (dirty reason), 72%
    # ------------------------------------------------------------------
    d4 = _drive("Drive 4", media_present=True, phys=phys_known)
    disc_rip_mkv = _disc(d4, DiscType.dvd, DiscStatus.ripping,
                         rip_method="makemkv", rip_reason="dirty",
                         temp_name="Interstellar", volume_label="INTERSTELLAR")
    _rip_job(disc_rip_mkv, d4, JobStatus.running,
             progress_percent=72, progress_stage="Saving title 1/3")

    # ------------------------------------------------------------------
    # Drive 5 — Ripping CD via cdparanoia, 61%
    # ------------------------------------------------------------------
    d5 = _drive("Drive 5", media_present=True, phys=phys_known)
    disc_rip_cd = _disc(d5, DiscType.cd, DiscStatus.ripping,
                        volume_label="DARKSIDE", mb_lookup_status="pending")
    _rip_job(disc_rip_cd, d5, JobStatus.running,
             progress_percent=61, progress_stage="Track 7/10")

    # ------------------------------------------------------------------
    # Drive 6 — Clean rip, name confirmed; appears in identification queue
    # with Identify button (no catalog_id yet)
    # ------------------------------------------------------------------
    d6 = _drive("Drive 6", media_present=True, phys=phys_known)
    disc_clean = _disc(d6, DiscType.dvd, DiscStatus.ripped,
                       rip_method="dvdbackup", rip_quality="clean",
                       temp_name="Gladiator", name_confirmed=True,
                       volume_label="GLADIATOR")

    # ------------------------------------------------------------------
    # Drive 7 — Dirty rip, name NOT confirmed; appears in identification
    # queue with name input
    # ------------------------------------------------------------------
    d7 = _drive("Drive 7", media_present=True, phys=phys_known)
    disc_dirty = _disc(d7, DiscType.dvd, DiscStatus.ripped,
                       rip_method="dvdbackup", rip_quality="dirty",
                       temp_name="Alien", volume_label="ALIEN")

    # ------------------------------------------------------------------
    # Drive 8 — Failed rip; appears in identification queue with Failed badge
    # ------------------------------------------------------------------
    d8 = _drive("Drive 8", media_present=True, phys=phys_known)
    disc_failed = _disc(d8, DiscType.dvd, DiscStatus.error,
                        error_message="dvdbackup exited with status 1",
                        volume_label="UNKNOWN")

    # ------------------------------------------------------------------
    # Drive 9 — Not ripped (cancelled)
    # ------------------------------------------------------------------
    d9 = _drive("Drive 9", media_present=False, phys=phys_known)
    disc_cancelled = _disc(d9, DiscType.dvd, DiscStatus.cancelled,
                           volume_label="CANCELLED")

    # ------------------------------------------------------------------
    # Drive 10 — Tray open
    # ------------------------------------------------------------------
    d10 = _drive("Drive 10", media_present=False,
                 tray_open=True, phys=phys_known)

    # ------------------------------------------------------------------
    # Catalog entries (for DVD Catalogue and Identification pages)
    # ------------------------------------------------------------------
    def _cat(title, year=2000, mymovies_id=None, collection_number=None):
        c = Catalog(
            title=title,
            year=year,
            mymovies_id=mymovies_id or f"ui-{title[:10].replace(' ', '')}",
            media_type="movie",
            synced_at=_ago(hours=12),
            collection_number=collection_number,
        )
        s.add(c)
        s.flush()
        ids["catalog"].append(c.id)
        return c

    cat_gladiator   = _cat("Gladiator", 2000, collection_number=1)
    cat_alien       = _cat("Alien", 1979, collection_number=2)
    cat_inception   = _cat("Inception", 2010, collection_number=3)
    cat_matrix      = _cat("The Matrix", 1999, collection_number=4)
    cat_dark_knight = _cat("The Dark Knight", 2008, collection_number=5)
    cat_unripped_a  = _cat("Avatar", 2009, collection_number=6)
    cat_unripped_b  = _cat("Blade Runner 2049", 2017, collection_number=7)

    # ------------------------------------------------------------------
    # DVD discs for the catalogue (not drive-associated, fully ripped)
    # ------------------------------------------------------------------
    disc_gladiator = _disc(None, DiscType.dvd, DiscStatus.done,
                           rip_method="dvdbackup", rip_quality="clean",
                           temp_name="Gladiator", name_confirmed=True,
                           catalog=cat_gladiator,
                           disc_fingerprint="ifo:aabbccdd11223344")
    disc_alien = _disc(None, DiscType.dvd, DiscStatus.ripped,
                       rip_method="dvdbackup", rip_quality="dirty",
                       temp_name="Alien", name_confirmed=True,
                       catalog=cat_alien,
                       disc_fingerprint="ifo:eeff00112233aabb")
    disc_inception = _disc(None, DiscType.dvd, DiscStatus.ripped,
                           rip_method="makemkv", rip_quality="clean",
                           rip_reason="protected",
                           temp_name="Inception", name_confirmed=True,
                           catalog=cat_inception,
                           disc_fingerprint="ifo:1122334455667788")
    # name_confirmed=True so it stays out of the identification queue
    disc_matrix_err = _disc(None, DiscType.dvd, DiscStatus.error,
                            error_message="Protected disc, MakeMKV failed",
                            temp_name="The Matrix", name_confirmed=True,
                            catalog=cat_matrix,
                            disc_fingerprint="ifo:aabbccddeeff0011")
    # Unmatched rip, name confirmed → Identify button in queue
    disc_unmatched = _disc(None, DiscType.dvd, DiscStatus.ripped,
                           rip_method="dvdbackup", rip_quality="clean",
                           temp_name="Unknown Title", name_confirmed=True,
                           disc_fingerprint="ifo:deadbeefdeadbeef")
    # cat_unripped_a and cat_unripped_b have no disc rows — appear as "unripped"

    # ------------------------------------------------------------------
    # Additional standalone discs for a richer identification queue:
    # confirmed DVDs, no catalog_id → Identify button
    # ------------------------------------------------------------------
    disc_arrival = _disc(None, DiscType.dvd, DiscStatus.done,
                         rip_method="dvdbackup", rip_quality="clean",
                         temp_name="Arrival", name_confirmed=True,
                         disc_fingerprint="ifo:aa11bb22cc33dd44")
    disc_1917 = _disc(None, DiscType.dvd, DiscStatus.done,
                      rip_method="dvdbackup", rip_quality="clean",
                      temp_name="1917", name_confirmed=True,
                      disc_fingerprint="ifo:bb22cc33dd44ee55")
    disc_parasite = _disc(None, DiscType.dvd, DiscStatus.done,
                          rip_method="dvdbackup", rip_quality="clean",
                          temp_name="Parasite", name_confirmed=True,
                          disc_fingerprint="ifo:cc33dd44ee55ff66")

    # ------------------------------------------------------------------
    # Catalogue quality badge test discs
    # ------------------------------------------------------------------
    # Imported (legacy) disc: no rip_quality but ISO exists via import.
    # Must show "Unmatched Rip" + "◇ Legacy", NOT "No Rip".
    _disc(None, DiscType.dvd, DiscStatus.done,
          imported=True,
          temp_name="LegacyImport", name_confirmed=True,
          volume_label="LEGACY_IMPORT")
    # MakeMKV method + queued + no quality: reproduces the prod BRAVE bug
    # pattern where method alone previously produced a Clean badge.
    _disc(None, DiscType.dvd, DiscStatus.queued,
          rip_method="makemkv",
          temp_name="MkvQueued", name_confirmed=True,
          volume_label="MKV_QUEUED")
    # Previously ripped dirty, now re-queued: tests re-ripping badge suffix.
    _disc(None, DiscType.dvd, DiscStatus.queued,
          rip_method="dvdbackup", rip_quality="dirty",
          temp_name="RipAgain", name_confirmed=True,
          volume_label="RIP_AGAIN")
    # Dirty with main title intact (mt-intact → amber badge)
    _d_mt_intact = _disc(None, DiscType.dvd, DiscStatus.ripped,
                         rip_method="dvdbackup", rip_quality="dirty",
                         temp_name="DirtyIntact", name_confirmed=True,
                         volume_label="DIRTY_INTACT")
    _rj_mt_intact = _rip_job(_d_mt_intact, None, JobStatus.done,
                             outcome="dirty",
                             unreadable_bytes=500_000,
                             main_title_unreadable_bytes=0)
    _d_mt_intact.installed_rip_job_id = _rj_mt_intact.id
    # Dirty with main title affected (mt-affected → red badge)
    _d_mt_affected = _disc(None, DiscType.dvd, DiscStatus.ripped,
                           rip_method="dvdbackup", rip_quality="dirty",
                           temp_name="DirtyAffected", name_confirmed=True,
                           volume_label="DIRTY_AFFECTED")
    _rj_mt_affected = _rip_job(_d_mt_affected, None, JobStatus.done,
                               outcome="dirty",
                               unreadable_bytes=628_000_000,
                               main_title_unreadable_bytes=140_929_024)
    _d_mt_affected.installed_rip_job_id = _rj_mt_affected.id
    # Clean via ddrescue: rip_method=ddrescue, rip_quality=clean, no installed_rip_job_id
    # (mirrors prod rescue-made-clean discs: installed_rip_job_id is explicitly cleared)
    _disc(None, DiscType.dvd, DiscStatus.ripped,
          rip_method="ddrescue", rip_quality="clean",
          temp_name="CleanDdrescue", name_confirmed=True,
          volume_label="CLEAN_DDRESCUE")

    # ------------------------------------------------------------------
    # Rescue column fixtures
    # ------------------------------------------------------------------
    # State 1: uncleared rescue run, done, main title affected → "140.9 MB unread · X in main title"
    _d_rescue_dirty = _disc(None, DiscType.dvd, DiscStatus.ripped,
                            rip_method="dvdbackup", rip_quality="dirty",
                            temp_name="RescueDirty", name_confirmed=True,
                            volume_label="RESCUE_DIRTY")
    _rr_done = RescueRun(
        disc_id=_d_rescue_dirty.id,
        action="ddrescue",
        status="done",
        ddrescue_unreadable_bytes=147_849_216,
        main_title_unreadable_bytes=147_849_216,
        env="test",
        created_at=_ago(hours=3),
    )
    s.add(_rr_done)
    s.flush()
    ids["rescue_runs"].append(_rr_done.id)
    _rf_dirty = RescueFile(
        disc_id=_d_rescue_dirty.id,
        env="test",
        folder=f"rescue-{_d_rescue_dirty.id}-RESCUE_DIRTY",
        image_bytes=4_700_000_000,
        total_bytes=4_700_000_000,
        updated_at=_ago(hours=3),
    )
    s.add(_rf_dirty)
    s.flush()
    ids["rescue_files"].append(_rf_dirty.id)

    # State 2: ddrescue run currently running, no unreadable_bytes yet → "Running · …"
    _d_rescue_running = _disc(None, DiscType.dvd, DiscStatus.ripped,
                              rip_method="dvdbackup", rip_quality="dirty",
                              temp_name="RescueRunning", name_confirmed=True,
                              volume_label="RESCUE_RUNNING")
    _rr_running = RescueRun(
        disc_id=_d_rescue_running.id,
        action="ddrescue",
        status="running",
        ddrescue_unreadable_bytes=None,
        main_title_unreadable_bytes=None,
        env="test",
        created_at=_ago(minutes=10),
    )
    s.add(_rr_running)
    s.flush()
    ids["rescue_runs"].append(_rr_running.id)
    _rf_running = RescueFile(
        disc_id=_d_rescue_running.id,
        env="test",
        folder=f"rescue-{_d_rescue_running.id}-RESCUE_RUNNING",
        image_bytes=2_000_000_000,
        total_bytes=2_000_000_000,
        updated_at=_ago(minutes=5),
    )
    s.add(_rf_running)
    s.flush()
    ids["rescue_files"].append(_rf_running.id)

    # State 3: Failed disc with rescue run → shows figures (not "—")
    _d_rescue_failed = _disc(None, DiscType.dvd, DiscStatus.error,
                             rip_method=None, rip_quality=None,
                             temp_name="RescueFailed", name_confirmed=False,
                             volume_label="RESCUE_FAILED")
    _rr_failed = RescueRun(
        disc_id=_d_rescue_failed.id,
        action="ddrescue",
        status="done",
        ddrescue_unreadable_bytes=215_154_688,
        main_title_unreadable_bytes=215_154_688,
        env="test",
        created_at=_ago(hours=5),
    )
    s.add(_rr_failed)
    s.flush()
    ids["rescue_runs"].append(_rr_failed.id)
    _rf_failed = RescueFile(
        disc_id=_d_rescue_failed.id,
        env="test",
        folder=f"rescue-{_d_rescue_failed.id}-RESCUE_FAILED",
        image_bytes=4_500_000_000,
        total_bytes=4_500_000_000,
        updated_at=_ago(hours=5),
    )
    s.add(_rf_failed)
    s.flush()
    ids["rescue_files"].append(_rf_failed.id)

    # State 4: "Installed" → CleanDdrescue above (rip_method=ddrescue, no rescue_file)
    # State 5: "—" → all other discs without rescue runs and rip_method != ddrescue

    # ------------------------------------------------------------------
    # CD discs (various identification states)
    # ------------------------------------------------------------------
    disc_cd_identified = _disc(None, DiscType.cd, DiscStatus.done,
                               rip_quality="clean",
                               album_title="The Dark Side of the Moon",
                               album_artist="Pink Floyd",
                               mb_lookup_status="found",
                               temp_name="The Dark Side of the Moon",
                               name_confirmed=True,
                               disc_fingerprint="cddb:12345678")
    disc_cd_identified2 = _disc(None, DiscType.cd, DiscStatus.ripped,
                                rip_quality="clean",
                                album_title="OK Computer",
                                album_artist="Radiohead",
                                mb_lookup_status="found",
                                temp_name="OK Computer",
                                name_confirmed=True,
                                disc_fingerprint="cddb:87654321")
    # In identification queue (album_title=None, mb_lookup_status=found — has candidates)
    disc_cd_unidentified = _disc(None, DiscType.cd, DiscStatus.ripped,
                                 rip_quality="clean",
                                 mb_lookup_status="found",
                                 temp_name="Unknown CD",
                                 disc_fingerprint="cddb:aabbccdd")
    # In identification queue (no match found)
    disc_cd_no_match = _disc(None, DiscType.cd, DiscStatus.ripped,
                             rip_quality="clean",
                             mb_lookup_status="not_found",
                             disc_fingerprint="cddb:11223344")
    # In identification queue (lookup pending)
    disc_cd_pending = _disc(None, DiscType.cd, DiscStatus.identifying,
                            mb_lookup_status="pending",
                            disc_fingerprint="cddb:55667788")
    # name_confirmed=True + album_title set → NOT in identification queue
    # (stays in CD catalogue as mb_error example)
    disc_cd_mb_error = _disc(None, DiscType.cd, DiscStatus.ripped,
                             mb_lookup_status="error",
                             album_title="MB Error Test",
                             album_artist="Various",
                             name_confirmed=True,
                             disc_fingerprint="cddb:99aabbcc")
    disc_cd_dirty = _disc(None, DiscType.cd, DiscStatus.ripped,
                          rip_quality="dirty",
                          album_title="Nevermind",
                          album_artist="Nirvana",
                          mb_lookup_status="found",
                          temp_name="Nevermind",
                          name_confirmed=True,
                          disc_fingerprint="cddb:ddeeff00")
    # Cancelled CD — tests that CdStatusBadge shows .status-pill.no-rip
    _disc(None, DiscType.cd, DiscStatus.cancelled,
          volume_label="CD_CANCELLED")

    # ------------------------------------------------------------------
    # CDTrack rows for identified CDs
    # ------------------------------------------------------------------
    def _tracks(disc, titles, artist=None):
        for i, title in enumerate(titles, 1):
            t = CDTrack(
                disc_id=disc.id,
                track_number=i,
                title=title,
                artist=artist,
                duration_seconds=240.0 + i * 10,
                rip_quality="good",
            )
            s.add(t)
            s.flush()
            ids["cd_tracks"].append(t.id)

    _tracks(disc_cd_identified, [
        "Speak to Me", "Breathe", "On the Run", "Time", "The Great Gig in the Sky",
        "Money", "Us and Them", "Any Colour You Like", "Brain Damage", "Eclipse",
    ], artist="Pink Floyd")
    _tracks(disc_cd_identified2, [
        "Airbag", "Paranoid Android", "Subterranean Homesick Alien", "Exit Music",
        "Let Down", "Karma Police", "Fitter Happier", "Electioneering",
        "Climbing Up the Walls", "No Surprises", "Lucky", "The Tourist",
    ], artist="Radiohead")
    _tracks(disc_cd_dirty, [
        "Smells Like Teen Spirit", "In Bloom", "Come as You Are", "Breed",
        "Lithium", "Polly", "Territorial Pissings", "Drain You",
        "Lounge Act", "Stay Away", "On a Plain", "Something in the Way",
    ], artist="Nirvana")

    # ------------------------------------------------------------------
    # LookupCandidate rows for the unidentified CD (shown in Identification)
    # ------------------------------------------------------------------
    def _candidate(disc, title, artist, year, track_count):
        lc = LookupCandidate(
            disc_id=disc.id,
            source="musicbrainz",
            candidate_data={
                "title": title,
                "artist": artist,
                "year": year,
                "track_count": track_count,
            },
            selected=False,
            created_at=_ago(hours=1),
        )
        s.add(lc)
        s.flush()
        ids["lookup_candidates"].append(lc.id)
        return lc

    _candidate(disc_cd_unidentified, "Unknown Album", "Unknown Artist", 2000, 10)
    _candidate(disc_cd_unidentified, "Similar Album", "Same Artist", 2001, 10)

    # Disc used by identify-panel UI tests: name confirmed, no album yet, has candidates.
    disc_cd_identify_test = _disc(None, DiscType.cd, DiscStatus.ripped,
                                  rip_quality="clean",
                                  name_confirmed=True,
                                  mb_lookup_status="found",
                                  temp_name="Identify Panel Test CD",
                                  disc_fingerprint="cddb:testtest1")
    _candidate(disc_cd_identify_test, "Test Album One", "Test Artist", 2020, 3)
    _candidate(disc_cd_identify_test, "Test Album Two", "Alt Artist", 2021, 3)
    ids["disc_cd_identify_test"] = disc_cd_identify_test.id

    # ------------------------------------------------------------------
    # EncodeJob rows (for DVD Encoders and CD Encoders pages)
    # ------------------------------------------------------------------
    def _encode_job(disc, profile, status, progress_percent=None,
                    progress_stage=None, eta_seconds=None, error_message=None,
                    track=None, completed_at=None):
        ej = EncodeJob(
            disc_id=disc.id,
            profile_id=profile.id,
            track_id=track.id if track else None,
            status=status,
            progress_percent=progress_percent,
            progress_stage=progress_stage,
            eta_seconds=eta_seconds,
            error_message=error_message,
            created_at=_ago(minutes=45),
            started_at=_ago(minutes=30) if status == JobStatus.running else None,
            completed_at=completed_at,
        )
        s.add(ej)
        s.flush()
        ids["encode_jobs"].append(ej.id)
        return ej

    if dvd_profile:
        _encode_job(disc_gladiator, dvd_profile, JobStatus.running,
                    progress_percent=68, progress_stage="Encoding", eta_seconds=180)
        _encode_job(disc_alien, dvd_profile, JobStatus.queued)
        _encode_job(disc_inception, dvd_profile, JobStatus.error,
                    error_message="HandBrake: unable to open source")
        _encode_job(disc_matrix_err, dvd_profile, JobStatus.superseded)
        _encode_job(disc_unmatched, dvd_profile, JobStatus.done,
                    completed_at=_ago(minutes=5))

    if cd_profile:
        tracks_dsotm = s.scalars(
            select(CDTrack).where(CDTrack.disc_id == disc_cd_identified.id)
        ).all()
        tracks_ok = s.scalars(
            select(CDTrack).where(CDTrack.disc_id == disc_cd_identified2.id)
        ).all()
        for i, track in enumerate(tracks_dsotm[:3]):
            status = JobStatus.running if i == 0 else JobStatus.queued
            _encode_job(disc_cd_identified, cd_profile, status,
                        progress_percent=(55 if i == 0 else None),
                        eta_seconds=(90 if i == 0 else None),
                        track=track)
        for track in tracks_ok[:2]:
            _encode_job(disc_cd_identified2, cd_profile, JobStatus.queued, track=track)
        if tracks_dsotm:
            _encode_job(disc_cd_identified, cd_profile, JobStatus.error,
                        error_message="flac: Permission denied",
                        track=tracks_dsotm[3] if len(tracks_dsotm) > 3 else tracks_dsotm[0])

    # ------------------------------------------------------------------
    # Historical RipJob rows for Drive Health stats
    # ------------------------------------------------------------------
    def _hist_rip(drive, outcome, dvdbackup_outcome="clean", makemkv_outcome=None,
                  dvdbackup_seconds=None, makemkv_seconds=None, iso_size_bytes=None,
                  offset_hours=0):
        completed = _ago(hours=24 + offset_hours)
        rj = RipJob(
            disc_id=None,
            drive_id=drive.id,
            status=JobStatus.done,
            created_at=_ago(hours=25 + offset_hours),
            started_at=_ago(hours=24, minutes=55 + offset_hours),
            completed_at=completed,
            outcome=outcome,
            dvdbackup_outcome=dvdbackup_outcome,
            makemkv_outcome=makemkv_outcome,
            dvdbackup_seconds=dvdbackup_seconds,
            makemkv_seconds=makemkv_seconds,
            iso_size_bytes=iso_size_bytes,
        )
        s.add(rj)
        s.flush()
        ids["rip_jobs"].append(rj.id)
        return rj

    # Drive 1: clean history
    for i in range(5):
        _hist_rip(d1, "clean", dvdbackup_seconds=180.0 + i * 10,
                  iso_size_bytes=4_500_000_000, offset_hours=i * 2)
    # Drive 3: mixed
    for i in range(3):
        _hist_rip(d3, "clean", dvdbackup_seconds=200.0, iso_size_bytes=4_000_000_000,
                  offset_hours=i * 2)
    _hist_rip(d3, "dirty", dvdbackup_outcome="dirty", offset_hours=6)
    _hist_rip(d3, "failed", dvdbackup_outcome="failed", offset_hours=8)
    # Drive 4: some MakeMKV jobs
    for i in range(2):
        _hist_rip(d4, "clean", dvdbackup_outcome="failed",
                  makemkv_outcome="clean", makemkv_seconds=300.0 + i * 20,
                  offset_hours=i * 2)
    _hist_rip(d4, "failed", dvdbackup_outcome="failed", makemkv_outcome="failed",
              offset_hours=4)
    # Drive 6: stellar record
    for i in range(8):
        _hist_rip(d6, "clean", dvdbackup_seconds=170.0 + i * 5,
                  iso_size_bytes=4_200_000_000, offset_hours=i * 3)
    # Drive 8: poor record — will be highlighted as underperforming
    for i in range(3):
        _hist_rip(d8, "failed", dvdbackup_outcome="failed", offset_hours=i * 2)
    _hist_rip(d8, "clean", dvdbackup_seconds=220.0, iso_size_bytes=3_800_000_000,
              offset_hours=6)
    _hist_rip(d8, "dirty", dvdbackup_outcome="dirty", offset_hours=8)

    s.commit()
    s.close()
    return ids


def cleanup_ui_fixtures(engine, ids: dict) -> None:
    Sess = sessionmaker(bind=engine)
    s = Sess()

    # Delete in reverse dependency order
    for rid in ids.get("rescue_files", []):
        obj = s.get(RescueFile, rid)
        if obj:
            s.delete(obj)
    s.flush()

    for rid in ids.get("rescue_runs", []):
        obj = s.get(RescueRun, rid)
        if obj:
            s.delete(obj)
    s.flush()

    for eid in ids.get("encode_jobs", []):
        obj = s.get(EncodeJob, eid)
        if obj:
            s.delete(obj)
    s.flush()

    for tid in ids.get("cd_tracks", []):
        obj = s.get(CDTrack, tid)
        if obj:
            s.delete(obj)
    s.flush()

    for lcid in ids.get("lookup_candidates", []):
        obj = s.get(LookupCandidate, lcid)
        if obj:
            s.delete(obj)
    s.flush()

    for rid in ids.get("rip_jobs", []):
        obj = s.get(RipJob, rid)
        if obj:
            s.delete(obj)
    s.flush()

    for did in ids.get("discs", []):
        obj = s.get(Disc, did)
        if obj:
            s.delete(obj)
    s.flush()

    for cid in ids.get("catalog", []):
        obj = s.get(Catalog, cid)
        if obj:
            s.delete(obj)
    s.flush()

    for drvid in ids.get("drives", []):
        obj = s.get(Drive, drvid)
        if obj:
            s.delete(obj)
    s.flush()

    for phid in ids.get("physical_drives", []):
        obj = s.get(PhysicalDrive, phid)
        if obj:
            s.delete(obj)
    s.flush()

    # Restore deactivated drives
    for drvid in ids.get("deactivated_drive_ids", []):
        obj = s.get(Drive, drvid)
        if obj:
            obj.active = True
    s.flush()

    s.commit()
    s.close()
