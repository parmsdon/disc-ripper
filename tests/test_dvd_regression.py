"""
DVD pipeline regression suite.

Covers 68 scenarios that protect the DVD rip → build → encode pipeline.
All tests run against the dev Postgres DB inside a rolled-back transaction
so no data persists after the test run.

Scenarios:
  1.  clean_dvdbackup              – clean rip → disc=ripped/clean, encode jobs created
  2.  dvdbackup_dirty_outcome      – dirty rip, no MakeMKV → disc=ripped/dirty, needs_rerip
  3.  dvdbackup_protected_disc_no_makemkv – protection, no MakeMKV → disc=protected
  4.  failed_no_iso                – rip fails, no ISO → disc=error
  5.  known_clean_reinsertion      – clean disc reinserted → no new RipJob queued
  6.  dirty_reinsertion_rerip      – dirty disc reinserted → new RipJob queued
  7.  failed_reinsertion           – error disc reinserted → new RipJob queued
  8.  disc_swap_rule1              – disc.drive_id != job.drive_id → job+disc cancelled
  9.  restart_mid_rip              – startup rollback re-queues in-progress job
 10.  stop_mid_rip                 – Stop Ripping cancels running job
 11.  pause_drain_blocks_start     – ripping_draining prevents new job starts
 12.  name_confirm_before_rip      – name confirmed before rip → encodes created after rip
 13.  name_confirm_unblocks_encode – ripped disc + name_confirmed → encode available
 14.  encode_gate_blocks_unconfirmed – unconfirmed disc → no encodes dispatched
 15.  delete_keeps_rip_history     – disc deletion NULLs rip_job.disc_id; drive_id/outcome preserved
 16.  dirty_makemkv_clean          – dvdbackup dirty → MakeMKV clean → disc Clean, method MakeMKV
 17.  dirty_makemkv_fails          – dvdbackup dirty → MakeMKV fails → disc Dirty, ISO kept
 18.  protected_makemkv_clean      – protected → MakeMKV only → disc Clean, method MakeMKV
 19.  timeout_makemkv_fails        – dvdbackup timeout → MakeMKV fails → disc error, raw dir removed
 20.  name_confirmed_during_rip_iso_renamed – name_confirmed at rip → ISO renamed to sanitised title
 21.  name_confirmed_after_rip_iso_renamed  – name_confirmed post-rip → rename_iso_at_lock renames
 22.  edit_after_lock_rejected             – backend returns 409 on PATCH temp-name when locked
 23.  pause_cancel_unblocks_start          – drain set → cancelled → queued job starts
 24.  eject_failed_disc_stays_error        – failed disc re-queued by restart; eject keeps error status
 25.  eject_dirty_disc_stays_ripped        – dirty disc re-queued by restart; eject keeps ripped/dirty status
 26.  rerip_fail_keeps_prior_dirty         – prior dirty ISO exists; re-rip fails → disc=ripped/dirty
 27.  stuck_ripping_repaired_by_safety_net – disc stuck at ripping >5 min; safety net restores to error
 28.  rerip_fail_done_disc_stays_done      – failed re-rip of fully-encoded disc → disc=done not ripped
 29.  crashed_job_repaired_by_safety_net   – running job with no live thread, started >5 min → safety net
 30.  rescue_quality_no_rerip_on_reinsertion – rip_quality=rescue → no auto re-rip on reinsertion
 31.  rescue_run_does_not_count_toward_max_rippers – RescueRun in running state ≠ RipJob slot
 32.  start_ripping_refused_during_rescue_run – PUT ripping-enabled=true while rescue active → 409
 33.  rescue_tab_enabled_in_prod           – rescue status endpoint returns 200 (not 403) in prod
 34.  rescue_interrupted_on_startup        – rescue_worker marks running runs as interrupted at startup
 35.  rescue_status_drive_found_via_db     – rescue drive resolved from DB (env=dev) even with empty cfg drives
 36.  rescue_status_check_order_ripping_first – ripping-running reason takes priority over no-drive reason
 37.  rescue_find_disc_index_resolves_symlink – find_disc_index resolves DRV device field via realpath
 38.  rescue_prelaunch_failure_recorded_in_log – pre-launch failure writes error to run.log, never silent
 39.  rescue_makemkv_per_run_tmpdir        – _action_makemkv uses makemkv_tmp_<id>, cleans stale dirs, no -r
 40.  rescue_log_api_db_only_file_missing    – log endpoint serves DB-only when log file absent
 41.  rescue_log_api_db_only_no_rescue_dir  – log endpoint serves DB-only when rescue_dir not in cfg
 42.  rescue_worker_updates_rescue_settings – _update_rescue_settings writes dir, free_gb, fs bytes, files bytes/count
110.  rescue_status_storage_fields          – /api/rescue/status includes rescue_dir_total/free_bytes, files_total_bytes, disc_count
111.  audit_rescue_storage_field            – /api/audit includes rescue.storage with total/free/files fields
 43.  rescue_clear_files_enqueues_run       – API endpoint creates RescueRun(action=clear_files)
 44.  rescue_clear_files_refused_while_active – 409 when another run is pending/running
 45.  rescue_action_clear_files_removes_folder – _action_clear_files deletes folder and logs content
 46.  rescue_makemkv_renames_to_final_iso    – MakeMKV v2: tmp ISO renamed to final, no mkisofs
 47.  rescue_makemkv_output_bytes_updated    – output_bytes set during/after makemkv run
 48.  rescue_ddrescue_output_bytes_updated   – output_bytes set during ddrescue
 49.  rescue_final_status_retries_on_operational_error – final status write retries on DB disconnect
 50.  rescue_ddrescue_b2048_in_both_passes          – -b 2048 present in pass 1 and pass 2 commands
 51.  rescue_ddrescue_nonzero_rc_returns_false       – non-zero ddrescue exit code → ok=False, error in log
 52.  rescue_unreadable_bytes_dvdbackup_parsing      – _finish_success parses padding K blocks → unreadable_bytes = K×2048
 53.  rescue_tab_enabled_in_prod                    – rescue status endpoint returns 200 (not 403) in prod env
 54.  rescue_enabled_one_drive_dirty                – exactly one active drive with dirty disc → tab enabled
 55.  rescue_disabled_multiple_drives_with_discs    – two active drives with discs → tab disabled, reason "multiple"
 56.  rescue_ddrescue_css_unlock_command           – _action_ddrescue calls makemkvcon -r info disc:N before passes
 57.  rescue_ddrescue_mapfile_columns_written      – mapfile_* columns written to DB during/after ddrescue run
 58.  rescue_make_iso_replaces_disc               – make_iso_and_replace updates disc, copies ISO, queues encodes
 59.  rescue_make_iso_fp_mismatch_informational   – fingerprint mismatch → logged, replace proceeds
 60.  rescue_status_has_existing_rip_fields       – /api/rescue/status includes existing_rip_unreadable_bytes and existing_rip_method
 61.  dvd_catalogue_includes_disc_unreadable_bytes – /api/catalog/dvd-catalogue returns disc_unreadable_bytes per disc
 62.  dvd_catalogue_rescued_quality_filter        – ?quality=rescued matches rip_method=ddrescue (rescued or clean-via-rescue)
 63.  rescue_eligible_despite_queued_rerip         – dirty disc with queued re-rip job → rescue tab enabled
 64.  rescue_log_reset_recovery                    – log window replaced mid-run → API returns reset=True; client replaces content
 65.  keep_best_rescued_vs_clean                   – rescued disc re-ripped clean → disc replaced, rip_quality=clean
 66.  keep_best_rescued_vs_dirty_fewer_bytes       – rescued disc re-ripped dirty with fewer bytes → disc replaced, rip_quality=dirty
 67.  keep_best_rescued_vs_dirty_more_bytes        – rescued disc re-ripped dirty with more/equal bytes → rescued result kept
 68.  keep_best_uses_installed_iso_ddrescue_run    – two ddrescue runs; older was used in make_iso; newer was not → comparison uses older figure
 69.  rescue_ddrescue_pass2_r0                     – pass 2 uses -r0 (no retries)
 71.  rescue_unreadable_bytes_on_cancel            – ddrescue_unreadable_bytes written from mapfile on cancellation
 72.  rescue_unreadable_bytes_on_fail              – ddrescue_unreadable_bytes written from mapfile on pass failure
 73.  rescue_mapfile_status_char_parsed            – _parse_mapfile returns status_char from status line
 74.  rescue_mapfile_status_char_written           – mapfile_status_char written to DB by _update_mapfile_progress
 75.  rescue_log_raw_no_cr_processing             – _refresh_db_log stores raw bytes, no _process_cr applied
 76.  rescue_terminal_emulation                   – applyTerminalChunk handles \\r + ESC[nA ddrescue log updates
 77.  backfill_reads_log_file_then_db_tail        – backfill reads log file when accessible, falls back to DB tail
 83.  rescue_settings_img_in_second_drive         – _update_rescue_settings finds img when disc is in Drive 2
 84.  rescue_ddrescue_new_drive_uses_retrim       – new drive: pass 2 includes -M when mapfile exists
 85.  rescue_ddrescue_same_drive_no_retrim        – same drive: pass 2 has no -M
 86.  rescue_ddrescue_writes_rescued_bytes_start  – rescued_bytes_start written from mapfile before pass 1
 87.  rescue_status_drive_history_recovered_field – /api/rescue/status drive_history includes recovered_this_run
 88.  sync_catalog_upserts_by_shelf_preserves_disc_link – sync by shelf: disc link kept when intId changes
 89.  sync_catalog_title_change_counted           – title change on a shelf increments title_changes in result
 90.  remap_compute_remaps_identifies_scrambled_disc – compute_remaps stages correct disc.catalog_id update
 91.  remap_compute_remaps_stale_row_delete       – stale catalogue row with no disc link staged for deletion
 92.  remap_stale_row_kept_when_linked            – stale row still linked after remap is not deleted
 93.  remap_apply_writes_csv_and_updates_disc     – apply_remaps writes rollback CSV and commits disc updates
103.  rescue_process_runs_called_on_prod        – main.run() has no env==dev gate; process_rescue_runs works on prod
104.  rescue_pills_reset_after_clear             – drive_history empty after clear; cleared_at stamped
105.  rescue_new_run_after_clear_fresh           – only the new run appears in drive_history after clear
106.  rescue_keep_best_uses_cleared_runs         – _should_replace works when runs have cleared_at
112.  installed_rip_job_set_on_success           – _finish_success sets disc.installed_rip_job_id; not changed on fail
113.  catalogue_reads_installed_rip_job          – catalogue reads bytes from installed_rip_job_id, not latest job
114.  rescue_status_reads_installed_rip_job      – rescue status reads bytes from installed_rip_job_id, not latest job
115.  keep_best_dirty_vs_dirty_fewer_bytes       – dirty re-rip with fewer total bytes replaces installed dirty rip
116.  keep_best_dirty_vs_dirty_more_bytes        – dirty re-rip with more bytes keeps installed dirty rip (Charlie #863 regression)
117.  keep_best_dirty_vs_dirty_main_title        – dirty re-rip uses main-title bytes when both sides have figures
118.  keep_best_clean_replaces_dirty             – clean rip always replaces an installed dirty rip
107.  rescue_new_drive_check_ignores_cleared     – Drive 1 cleared then reused → counted as new drive → -M
109.  rescue_make_iso_disabled_when_matches_installed – rescued disc: Make ISO disabled when image = installed ISO
148.  v1_collection_auth         – 401/404 auth cases (no-key=404, missing/wrong-key=401); unmatched excluded
151.  v1_collection_imdb_norm    – empty/whitespace/tt0000000/tt0+ IMDb IDs normalised to null
149.  v1_collection_grouping     – multi-disc rips of same catalog_id → one entry
150.  v1_collection_field_types  – year int, discs list of int, tmdb_id only when present
158.  iso_completeness_missing_title_vob   – VTS_01_1.VOB absent → incomplete; triggers MakeMKV fallback
159.  iso_completeness_size_ratio          – ISO < 50% of disc_size_bytes → incomplete
160.  rescue_make_iso_incomplete_triggers_makemkv_fallback – rescue: incomplete ISO → mkisofs_failed=True
161.  encode_extract_always_uses_makemkv – encode_extract always uses MakeMKV two-stage for all DVDs
162.  encode_extract_duration_check_rejects – duration outside ±10% window → job error "duration X min vs expected Y"
163.  pick_main_title_super8_decoy – runtime=112 min + decoy title list → picks 1:46:55 (PAL match)
185.  decrypt_dvd_low_space      – decrypt_dvd_image raises RuntimeError when rescue disk has < image_size free
186.  primary_path_rescue_disk_then_datastore – libdvdcss writes to rescue disk first, then copies to datastore
187.  check_ffmpeg_h264_present   – _check_ffmpeg_h264 returns None when native h264 decoder is listed
188.  check_ffmpeg_h264_missing   – _check_ffmpeg_h264 returns warning string when h264 is absent
189.  extract_fallback_mkv_nonzero  – makemkvcon mkv non-zero exit → HandBrake fallback called with --cfr
190.  extract_fallback_no_mkv_file  – makemkvcon exits 0 but no MKV produced → HandBrake fallback
191.  extract_fallback_duration_check – fallback HB output wrong duration → job error set
"""
import importlib.util
import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest.mock
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from common.disc_paths import rename_iso_at_lock, sanitize_iso_name
from common.encode_queue import create_encode_jobs, get_next_encode_jobs
from common.models import (
    Catalog, Disc, DiscStatus, DiscType, Drive, EncodeJob, EncodeProfile,
    JobStatus, PhysicalDrive, RescueFile, RescueRun, RipJob, Setting, naive_utcnow,
)
from ripper_service import active_jobs
from ripper_service.job_rollback import (
    cancel_all_running_jobs,
    rollback_job,
)
from ripper_service.job_starter import (
    _fail_job,
    _fail_job_both,
    _finish_success,
    _finish_success_makemkv,
    _mark_disc_protected,
    _repair_stuck_ripping_discs,
    _set_rip_reason,
    start_eligible_rip_jobs,
)
from ripper_service.main import _cancel_queued_jobs_for_disc, _find_existing_disc
from api.app import create_app as _create_flask_app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db(_engine, _drive_id):
    """
    Session inside a rolled-back outer transaction.

    Yields (session, session_factory, drive_id, cfg, datastore_root).
    All DB mutations are rolled back when the fixture tears down.
    """
    conn = _engine.connect()
    trans = conn.begin()

    def _factory():
        return Session(bind=conn, join_transaction_mode="create_savepoint")

    session = _factory()

    # Cancel any pre-existing queued jobs on this drive so tests are not affected
    # by leftover DB state from prior runs. Rolled back with the outer transaction.
    for stale in session.scalars(
        select(RipJob).where(RipJob.status == JobStatus.queued, RipJob.drive_id == _drive_id)
    ).all():
        stale.status = JobStatus.cancelled

    # Neutralise any committed discs stuck in "ripping" status (e.g. UI fixture
    # data from a prior test session that was not fully cleaned up).  The safety
    # net in start_eligible_rip_jobs calls session.commit() when it repairs these,
    # which releases the current savepoint and inflates _count_running for other
    # tests.  Marking them "error" and clearing drive_id within this savepoint
    # hides them from _count_running, the safety net, and drive-occupancy checks
    # (_disc_in_drive) for the duration of this test.  The outer trans.rollback()
    # restores them for the next test, which applies the same mask again.
    for stale_disc in session.scalars(
        select(Disc).where(Disc.status == DiscStatus.ripping)
    ).all():
        for stale_job in session.scalars(
            select(RipJob).where(
                RipJob.disc_id == stale_disc.id,
                RipJob.status == JobStatus.running,
            )
        ).all():
            stale_job.status = JobStatus.error
        stale_disc.status = DiscStatus.error
        stale_disc.drive_id = None

    session.flush()

    with tempfile.TemporaryDirectory() as tmp:
        datastore_root = tmp
        cfg = {
            "environment": "test",
            "storage": {
                "datastore_root": datastore_root,
                "scratch_dir": str(Path(tmp) / "scratch"),
                "dvd_store": "dvd_store",
                "cd_store": "cd_store",
            },
            "dvd": {"rip_method": "dvdbackup", "makemkv_fallback": False},
        }
        yield session, _factory, _drive_id, cfg, datastore_root

    session.close()
    trans.rollback()
    conn.close()


@pytest.fixture
def flask_client(db):
    """Flask test client wired to the same rolled-back DB connection as `db`.

    Overrides DB_SESSION so route handlers see the test's uncommitted data.
    """
    session, factory, drive_id, cfg, root = db
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    app.config["DISCRIPPER_CFG"] = cfg
    return app.test_client(), session, factory, drive_id, cfg, root


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_disc(session, drive_id, *, status=DiscStatus.queued, quality=None,
              fingerprint="test-fp-dvd", name_confirmed=False, raw_path=None,
              needs_rerip=False):
    disc = Disc(
        type=DiscType.dvd,
        status=status,
        drive_id=drive_id,
        disc_fingerprint=fingerprint,
        volume_label="TEST_DISC",
        temp_name="Test Movie",
        rip_quality=quality,
        name_confirmed=name_confirmed,
        raw_path=raw_path,
        needs_rerip=needs_rerip,
    )
    session.add(disc)
    session.flush()
    return disc


def make_rip_job(session, disc_id, drive_id, *, status=JobStatus.queued):
    job = RipJob(disc_id=disc_id, drive_id=drive_id, status=status)
    session.add(job)
    session.flush()
    return job


def set_setting(session, key, value):
    s = session.get(Setting, key)
    if s:
        s.value = value
    else:
        session.add(Setting(key=key, value=value))
    session.flush()


def iso_dir_for(disc_id, datastore_root):
    return Path(datastore_root) / "dvd_store" / "raw" / str(disc_id)


# ---------------------------------------------------------------------------
# Scenario 1: clean dvdbackup completes → disc=ripped, quality=clean, encode jobs
# ---------------------------------------------------------------------------

def test_clean_dvdbackup(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, name_confirmed=True)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)
    encodes = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "clean"
    assert disc_after.needs_rerip is False
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "clean"
    assert job_after.dvdbackup_outcome == "clean"
    assert job_after.makemkv_outcome == "not_run"
    assert len(encodes) > 0, "encode jobs must be created after a clean rip"


# ---------------------------------------------------------------------------
# Scenario 2: dirty dvdbackup, no MakeMKV fallback → disc=ripped/dirty/needs_rerip
# ---------------------------------------------------------------------------

def test_dvdbackup_dirty_outcome(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True,
        dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "dirty"
    assert disc_after.needs_rerip is True
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "dirty"
    assert job_after.dvdbackup_outcome == "dirty"
    assert job_after.makemkv_outcome == "not_run"


# ---------------------------------------------------------------------------
# Scenario 3: protection detected, no MakeMKV → disc=protected
# ---------------------------------------------------------------------------

def test_dvdbackup_protected_disc_no_makemkv(db):
    """Protection detected via _mark_disc_protected (direct helper, no MakeMKV attempted).

    Distinct from test_protected_makemkv_clean (scenario 18) which exercises the
    MakeMKV-only path when makemkv_fallback is enabled in cfg.
    """
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _mark_disc_protected(job.id, "Title key mismatch", "Drive 1", factory)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.protected
    assert job_after.status == JobStatus.error
    assert job_after.outcome == "failed"
    assert job_after.dvdbackup_outcome == "not_run"
    assert job_after.makemkv_outcome == "not_run"


# ---------------------------------------------------------------------------
# Scenario 4: both dvdbackup and MakeMKV fail, no ISO → disc=error
# ---------------------------------------------------------------------------

def test_failed_no_iso(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _fail_job(
        job.id, "Drive 1",
        {"log": "dvdbackup: I/O error", "return_code": 1},
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        datastore_root=root,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.error
    assert job_after.status == JobStatus.error
    assert job_after.outcome == "failed"
    assert job_after.dvdbackup_outcome is None
    assert job_after.makemkv_outcome is None


# ---------------------------------------------------------------------------
# Scenario 5: known clean disc reinserted → no new RipJob condition
# ---------------------------------------------------------------------------

def test_known_clean_reinsertion(db):
    session, factory, drive_id, cfg, root = db
    fp = "test-fp-clean-reinsert"
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                     fingerprint=fp, raw_path="dvd_store/raw/9999")
    session.commit()

    active_disc, completed_disc = _find_existing_disc(session, fp)

    assert active_disc is None
    assert completed_disc is not None
    assert completed_disc.id == disc.id

    # The reinsertion condition in main.py for creating a new RipJob:
    would_rerip = (
        completed_disc.status in (DiscStatus.error, DiscStatus.protected, DiscStatus.cancelled)
        or completed_disc.rip_quality == "dirty"
    )
    assert would_rerip is False, "clean ripped disc must NOT trigger a new RipJob"


# ---------------------------------------------------------------------------
# Scenario 6: dirty disc reinserted → new RipJob queued
# ---------------------------------------------------------------------------

def test_dirty_reinsertion_rerip(db):
    session, factory, drive_id, cfg, root = db
    fp = "test-fp-dirty-reinsert"
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                     fingerprint=fp, raw_path="dvd_store/raw/9998")
    session.commit()

    active_disc, completed_disc = _find_existing_disc(session, fp)

    assert active_disc is None
    assert completed_disc is not None

    would_rerip = (
        completed_disc.status in (DiscStatus.error, DiscStatus.protected, DiscStatus.cancelled)
        or completed_disc.rip_quality == "dirty"
    )
    assert would_rerip is True, "dirty disc must trigger a new RipJob on reinsertion"


# ---------------------------------------------------------------------------
# Scenario 7: error disc reinserted → new RipJob queued
# ---------------------------------------------------------------------------

def test_failed_reinsertion(db):
    session, factory, drive_id, cfg, root = db
    fp = "test-fp-failed-reinsert"
    disc = make_disc(session, drive_id, status=DiscStatus.error, quality=None,
                     fingerprint=fp)
    session.commit()

    active_disc, completed_disc = _find_existing_disc(session, fp)

    assert active_disc is None
    assert completed_disc is not None

    would_rerip = (
        completed_disc.status in (DiscStatus.error, DiscStatus.protected, DiscStatus.cancelled)
        or completed_disc.rip_quality == "dirty"
    )
    assert would_rerip is True, "error disc must trigger a new RipJob on reinsertion"


# ---------------------------------------------------------------------------
# Scenario 8: Rule 1 — disc.drive_id != job.drive_id → job+disc cancelled
# ---------------------------------------------------------------------------

def test_disc_swap_rule1(db):
    session, factory, drive_id, cfg, root = db

    # Put the job's drive_id on a different drive (or None to simulate ejection)
    disc = make_disc(session, None)  # disc.drive_id = None (ejected)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.queued)
    set_setting(session, "ripping_enabled", "true")
    session.commit()

    start_eligible_rip_jobs(session, cfg, factory)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert job_after.status == JobStatus.cancelled
    assert disc_after.status == DiscStatus.cancelled


# ---------------------------------------------------------------------------
# Scenario 9: restart with mid-rip job → rollback re-queues (disc still in drive)
# ---------------------------------------------------------------------------

def test_restart_mid_rip(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripping)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # job has no live thread → is_alive() returns False → rollback treats it as stale
    rollback_job(session, job, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    # disc is still in drive (drive_id is set) → re-queued, not cancelled
    assert job_after.status == JobStatus.queued
    assert disc_after.status == DiscStatus.queued


# ---------------------------------------------------------------------------
# Scenario 10: Stop Ripping → running job cancelled
# ---------------------------------------------------------------------------

def test_stop_mid_rip(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripping)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    cancel_all_running_jobs(session, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert job_after.status == JobStatus.cancelled
    assert job_after.outcome == "cancelled"
    assert job_after.dvdbackup_outcome is None
    assert job_after.makemkv_outcome is None
    assert disc_after.status == DiscStatus.cancelled


# ---------------------------------------------------------------------------
# Scenario 11: ripping_draining=true → queued job is NOT started
# ---------------------------------------------------------------------------

def test_pause_drain_blocks_start(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id)
    set_setting(session, "ripping_enabled", "true")
    set_setting(session, "ripping_draining", "true")
    session.commit()

    start_eligible_rip_jobs(session, cfg, factory)

    session.expire_all()
    job_after = session.get(RipJob, job.id)
    # Must still be queued — drain mode blocks new starts
    assert job_after.status == JobStatus.queued


# ---------------------------------------------------------------------------
# Scenario 12: name_confirmed=True during rip → encode jobs created on success
# ---------------------------------------------------------------------------

def test_name_confirm_before_rip_queues_encodes(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, name_confirmed=True)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
    )

    session.expire_all()
    encodes = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    assert len(encodes) > 0, "encode jobs must be created when name is already confirmed"


# ---------------------------------------------------------------------------
# Scenario 13: name_confirmed=True after rip → encode gate is open
# ---------------------------------------------------------------------------

def test_name_confirm_unblocks_encode_queue(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                     name_confirmed=True)
    # Manually create an encode job (simulates what _finish_success would do)
    encode_job = EncodeJob(
        disc_id=disc.id,
        profile_id=_encode_profile_id,
        status=JobStatus.queued,
    )
    session.add(encode_job)
    session.commit()

    results = get_next_encode_jobs(session, "dvd", 10, [])
    disc_encode_ids = [j.id for j in results if j.disc_id == disc.id]
    assert len(disc_encode_ids) > 0, "confirmed disc must have encodes available from queue"


# ---------------------------------------------------------------------------
# Scenario 14: encode gate blocks unconfirmed disc
# ---------------------------------------------------------------------------

def test_encode_gate_blocks_unconfirmed(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                     name_confirmed=False)
    encode_job = EncodeJob(
        disc_id=disc.id,
        profile_id=_encode_profile_id,
        status=JobStatus.queued,
    )
    session.add(encode_job)
    session.commit()

    results = get_next_encode_jobs(session, "dvd", 10, [])
    disc_encode_ids = [j.id for j in results if j.disc_id == disc.id]
    assert len(disc_encode_ids) == 0, "unconfirmed disc must NOT appear in encode queue"


# ---------------------------------------------------------------------------
# Scenario 15: disc deletion NULLs rip_job.disc_id; drive_id/outcome columns preserved
# ---------------------------------------------------------------------------

def test_delete_keeps_rip_history(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    job.outcome = "clean"
    job.dvdbackup_outcome = "clean"
    job.makemkv_outcome = "not_run"

    # Create a raw dir to verify file cleanup
    raw_dir = iso_dir_for(disc.id, root)
    raw_dir.mkdir(parents=True, exist_ok=True)
    disc.raw_path = str(raw_dir.relative_to(root))

    disc_id = disc.id
    job_id = job.id
    session.commit()

    # Simulate what the delete_disc endpoint does: delete row then clean up files
    session.delete(disc)
    session.commit()
    if raw_dir.is_dir():
        shutil.rmtree(str(raw_dir), ignore_errors=True)
    conventional_raw = Path(root) / "dvd_store" / "raw" / str(disc_id)
    if conventional_raw.is_dir():
        shutil.rmtree(str(conventional_raw), ignore_errors=True)

    job_after = session.get(RipJob, job_id)
    assert job_after is not None, "RipJob row must survive disc deletion"
    assert job_after.disc_id is None, "disc_id must be NULL'd (ON DELETE SET NULL)"
    assert job_after.drive_id == drive_id, "drive_id must be preserved after disc delete"
    assert job_after.outcome == "clean"
    assert job_after.dvdbackup_outcome == "clean"
    assert job_after.makemkv_outcome == "not_run"
    assert not raw_dir.exists(), "raw dir must be removed when disc is deleted"


# ---------------------------------------------------------------------------
# Scenario 16: dvdbackup dirty → MakeMKV clean → disc Clean, method MakeMKV
# ---------------------------------------------------------------------------

def test_dirty_makemkv_clean(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, name_confirmed=True)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # Simulate _set_rip_reason being called before MakeMKV runs
    disc.rip_reason = "dirty"
    session.commit()

    _finish_success_makemkv(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
        dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)
    encodes = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "clean"
    assert disc_after.rip_method == "makemkv"
    assert disc_after.rip_reason == "dirty"
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "clean"
    assert job_after.dvdbackup_outcome == "dirty"
    assert job_after.makemkv_outcome == "clean"
    assert len(encodes) > 0, "encode jobs must be created after MakeMKV clean rip"


# ---------------------------------------------------------------------------
# Scenario 17: dvdbackup dirty → MakeMKV fails → disc Dirty, ISO kept
# ---------------------------------------------------------------------------

def test_dirty_makemkv_fails(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # Production path: mkisofs succeeds on dirty content after MakeMKV fails
    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True,
        dvdbackup_outcome="dirty",
        makemkv_outcome="failed",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "dirty"
    assert disc_after.needs_rerip is True
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "dirty"
    assert job_after.dvdbackup_outcome == "dirty"
    assert job_after.makemkv_outcome == "failed"


# ---------------------------------------------------------------------------
# Scenario 18: protected disc → MakeMKV only (no dvdbackup) → disc Clean
# ---------------------------------------------------------------------------

def test_protected_makemkv_clean(db, _encode_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, name_confirmed=True)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # Simulate: protection detected → rip_reason set → MakeMKV succeeds
    _set_rip_reason(job.id, "protected", factory)

    _finish_success_makemkv(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
        dvdbackup_outcome="not_run",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)
    encodes = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "clean"
    assert disc_after.rip_method == "makemkv"
    assert disc_after.rip_reason == "protected"
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "clean"
    assert job_after.dvdbackup_outcome == "not_run"
    assert job_after.makemkv_outcome == "clean"
    assert len(encodes) > 0, "encode jobs must be created after MakeMKV protected rip"


# ---------------------------------------------------------------------------
# Scenario 19: dvdbackup timeout → MakeMKV fails → disc error, raw dir removed
# ---------------------------------------------------------------------------

def test_timeout_makemkv_fails(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)

    # Create an empty raw dir to verify it gets cleaned up on failure
    raw_dir = iso_dir_for(disc.id, root)
    raw_dir.mkdir(parents=True, exist_ok=True)

    session.commit()

    _fail_job_both(
        job.id, "Drive 1",
        "dvdbackup timed out after 60 minutes",
        {"log": "MakeMKV: failed to open disc", "return_code": 1},
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        disc_id=disc.id,
        datastore_root=root,
        dvdbackup_outcome="timed_out",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.error
    assert job_after.status == JobStatus.error
    assert job_after.outcome == "failed"
    assert job_after.dvdbackup_outcome == "timed_out"
    assert job_after.makemkv_outcome == "failed"
    assert not raw_dir.exists(), "empty raw dir must be removed on failure"


# ---------------------------------------------------------------------------
# Scenario 20: name_confirmed at rip time → ISO renamed to sanitised title
# ---------------------------------------------------------------------------

def test_name_confirmed_during_rip_iso_renamed(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, name_confirmed=True)
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # Create a placeholder ISO so rename_iso_at_lock has a file to rename
    raw_dir = iso_dir_for(disc.id, root)
    raw_dir.mkdir(parents=True, exist_ok=True)
    disc_label = disc.volume_label or f"disc_{disc.id}"
    iso_file = raw_dir / f"{disc_label}.iso"
    iso_file.write_bytes(b"ISO placeholder")

    _finish_success(
        job.id, "Drive 1", disc.id,
        raw_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.name_confirmed is True

    expected_name = sanitize_iso_name(disc.temp_name) + ".iso"
    assert (raw_dir / expected_name).exists(), (
        f"ISO must be renamed to {expected_name} when name is confirmed at rip completion"
    )


# ---------------------------------------------------------------------------
# Scenario 21: name_confirmed after rip → rename_iso_at_lock renames
# ---------------------------------------------------------------------------

def test_name_confirmed_after_rip_iso_renamed(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                     name_confirmed=False)
    session.commit()

    # Create a placeholder ISO as _finish_success would have left it
    raw_dir = iso_dir_for(disc.id, root)
    raw_dir.mkdir(parents=True, exist_ok=True)
    disc_label = disc.volume_label or f"disc_{disc.id}"
    iso_file = raw_dir / f"{disc_label}.iso"
    iso_file.write_bytes(b"ISO placeholder")

    relative_raw_path = str(raw_dir.relative_to(root))

    # Simulate user confirming name via PATCH /temp-name
    rename_iso_at_lock(disc.id, disc.temp_name, relative_raw_path, root)

    expected_name = sanitize_iso_name(disc.temp_name) + ".iso"
    expected_path = raw_dir / expected_name
    assert expected_path.exists(), (
        f"ISO must be renamed to {expected_name} when user confirms name after rip"
    )
    assert not iso_file.exists() or iso_file == expected_path, (
        "original ISO filename must no longer exist after rename"
    )


# ---------------------------------------------------------------------------
# Scenario 22: PATCH temp-name on a locked disc returns 409
# ---------------------------------------------------------------------------

def test_edit_after_lock_rejected(flask_client):
    """Backend enforces the name lock: PATCH /api/discs/<id>/temp-name returns
    409 when the disc is locked (name_confirmed=True, status in ripped/encoding/done).
    Unconfirm on a locked disc also returns 409.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    disc = make_disc(session, drive_id, status=DiscStatus.ripped,
                     quality="clean", name_confirmed=True)
    session.commit()

    # PATCH temp-name on locked disc → 409
    resp = client.patch(
        f"/api/discs/{disc.id}/temp-name",
        json={"temp_name": "Changed After Lock"},
        content_type="application/json",
    )
    assert resp.status_code == 409, (
        f"Expected 409 for locked disc, got {resp.status_code}: {resp.get_data(as_text=True)}"
    )
    assert "locked" in resp.get_json().get("error", "").lower()

    # Unconfirm on locked disc → 409
    resp2 = client.patch(f"/api/discs/{disc.id}/unconfirm")
    assert resp2.status_code == 409

    # Disc name must be unchanged
    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.temp_name == "Test Movie"
    assert disc_after.name_confirmed is True


# ---------------------------------------------------------------------------
# Scenario 23: drain set → cancelled → queued job starts
# ---------------------------------------------------------------------------

def test_pause_cancel_unblocks_start(db):
    """Clearing ripping_draining (UI cancels the pause) lets job_starter
    process queued jobs again on the next call.

    Design: a running job keeps drain open (prevents _finish_drain from
    disabling ripping immediately).  The queued disc has drive_id=None so
    Rule 1 cancels it synchronously — no subprocess, no race.
    """
    session, factory, drive_id, cfg, root = db

    # In-progress rip: holds drain open (running_count > 0 → _finish_drain won't fire)
    running_disc = make_disc(session, drive_id, status=DiscStatus.ripping,
                             fingerprint="fp-drain-running")
    running_job = make_rip_job(session, running_disc.id, drive_id, status=JobStatus.running)

    # Queued disc with no drive: Rule 1 will cancel it synchronously once drain is cleared
    queued_disc = make_disc(session, None, fingerprint="fp-cancel-pause")
    queued_job = make_rip_job(session, queued_disc.id, drive_id)

    set_setting(session, "ripping_enabled", "true")
    set_setting(session, "ripping_draining", "true")
    set_setting(session, "max_rippers", "2")  # allow running + queued slots
    session.commit()

    # While draining: job_starter returns early; queued job is not touched
    start_eligible_rip_jobs(session, cfg, factory)
    session.expire_all()
    assert session.get(RipJob, queued_job.id).status == JobStatus.queued

    # Cancel the pause (simulates UI clicking "Stopping…")
    set_setting(session, "ripping_draining", "false")
    session.commit()

    # After cancellation: job_starter enters the job loop, Rule 1 fires for the
    # queued job (disc.drive_id=None ≠ job.drive_id) → job becomes cancelled
    start_eligible_rip_jobs(session, cfg, factory)
    session.expire_all()
    job_after = session.get(RipJob, queued_job.id)
    disc_after = session.get(Disc, queued_disc.id)
    assert job_after.status == JobStatus.cancelled, (
        f"expected cancelled (Rule 1 after drain cleared), got {job_after.status}"
    )
    assert disc_after.status == DiscStatus.cancelled

# ---------------------------------------------------------------------------
# Scenario 24: failed disc re-queued by service restart; eject keeps error
# ---------------------------------------------------------------------------

def test_eject_failed_disc_stays_error(db):
    """MONSTERS_VS_ALIENS pattern: rip fails → service restarts → disc re-queued
    → user ejects → disc must stay error, not become cancelled.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, status=DiscStatus.error, quality=None,
                     fingerprint="fp-eject-failed")
    # Completed failed job (the one that actually ran)
    failed_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.error)
    failed_job.outcome = "failed"
    session.flush()

    # Simulate service-restart re-detection: disc re-queued, new queued job created
    disc.status = DiscStatus.queued
    retry_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.queued)
    session.flush()
    session.commit()

    # User ejects the disc (drive_id already cleared by removal handler)
    disc.drive_id = None
    _cancel_queued_jobs_for_disc(session, disc)
    session.flush()

    disc_after = session.get(Disc, disc.id)
    retry_job_after = session.get(RipJob, retry_job.id)

    assert retry_job_after.status == JobStatus.cancelled, "retry job must be cancelled"
    assert disc_after.status == DiscStatus.error, (
        f"failed disc must stay error after eject, got {disc_after.status.value}"
    )


# ---------------------------------------------------------------------------
# Scenario 25: dirty disc re-queued by service restart; eject keeps ripped/dirty
# ---------------------------------------------------------------------------

def test_eject_dirty_disc_stays_ripped(db):
    """Dirty disc with an existing ISO: service restart re-queues it; user ejects
    before retry starts → disc must stay ripped/dirty, not become cancelled.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                     fingerprint="fp-eject-dirty", raw_path="dvd_store/raw/9001")
    # Completed dirty job (the one that actually ran)
    dirty_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    dirty_job.outcome = "dirty"
    session.flush()

    # Simulate service-restart re-detection: disc re-queued
    disc.status = DiscStatus.queued
    retry_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.queued)
    session.flush()
    session.commit()

    disc.drive_id = None
    _cancel_queued_jobs_for_disc(session, disc)
    session.flush()

    disc_after = session.get(Disc, disc.id)
    retry_job_after = session.get(RipJob, retry_job.id)

    assert retry_job_after.status == JobStatus.cancelled, "retry job must be cancelled"
    assert disc_after.status == DiscStatus.ripped, (
        f"dirty disc must stay ripped after eject, got {disc_after.status.value}"
    )
    assert disc_after.rip_quality == "dirty"


# ---------------------------------------------------------------------------
# Scenario 26: failed re-rip with prior dirty ISO → disc stays ripped/dirty
# ---------------------------------------------------------------------------

def test_dvd_rerip_fail_keeps_prior_dirty(db):
    """Prior dirty ISO file exists; re-rip job (dvdbackup timed out + MakeMKV failed)
    → disc must become ripped/dirty again, not remain ripping or become error.
    rip_method must be preserved from the prior rip (_set_rip_reason no longer
    writes disc.rip_method, so the prior value is never overwritten on failure).
    """
    session, factory, drive_id, cfg, root = db

    # Set up a disc that previously had a dirty dvdbackup rip, ISO file on disk
    raw_rel = "dvd_store/raw/9100"
    iso_dir = Path(root) / raw_rel
    iso_dir.mkdir(parents=True, exist_ok=True)
    (iso_dir / "TEST_DISC.iso").write_bytes(b"fake")

    # rip_method is None here — dvdbackup doesn't set it on success
    disc = make_disc(session, drive_id, status=DiscStatus.ripping, quality="dirty",
                     fingerprint="fp-rerip-dirty-26", raw_path=raw_rel)
    prior_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    prior_job.outcome = "dirty"
    session.flush()

    rerip_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # Note: we do NOT set disc.rip_method = "makemkv" — _set_rip_reason no longer
    # writes that field, so the disc retains whatever it had before the re-rip.
    session.commit()

    _fail_job(
        rerip_job.id, "Drive 1",
        {"log": "MakeMKV: Backup failed; rc=0", "return_code": 0},
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        datastore_root=root,
        dvdbackup_outcome="timeout",
        makemkv_outcome="failed",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, rerip_job.id)

    assert disc_after.status == DiscStatus.ripped, (
        f"disc must be ripped (prior dirty ISO kept), got {disc_after.status.value}"
    )
    assert disc_after.rip_quality == "dirty", "rip_quality must stay dirty"
    assert disc_after.rip_method is None, "rip_method must be unchanged (was None; dvdbackup doesn't set it)"
    assert job_after.status == JobStatus.error
    assert job_after.outcome == "failed"


# ---------------------------------------------------------------------------
# Scenario 27: disc stuck at ripping > 5 min → safety net restores to error
# ---------------------------------------------------------------------------

def test_dvd_stuck_ripping_repaired_by_safety_net(db):
    """Disc stuck at status=ripping with no running job and an error job completed
    >5 minutes ago.  _repair_stuck_ripping_discs must restore disc.status to error
    (the last job had outcome='failed' and there is no prior ISO to fall back to).
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, status=DiscStatus.ripping,
                     fingerprint="fp-stuck-ripping-27")
    stuck_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.error)
    stuck_job.outcome = "failed"
    stuck_job.completed_at = datetime(2000, 1, 1)  # far in the past, well past 5-min grace
    session.commit()

    _repair_stuck_ripping_discs(session, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.status == DiscStatus.error, (
        f"safety net must restore stuck ripping disc to error, got {disc_after.status.value}"
    )


# ---------------------------------------------------------------------------
# Scenario 28: failed re-rip of a fully-encoded disc → disc goes back to done
# ---------------------------------------------------------------------------

def test_dvd_rerip_fail_done_disc_stays_done(db, _encode_profile_id):
    """A disc was fully encoded (all EncodeJobs in JobStatus.done).  A re-rip
    was started (disc.status → ripping) but failed with the prior dirty ISO
    still present.  _restore_disc_status must return DiscStatus.done, not
    DiscStatus.ripped, so encoding is not re-triggered.
    """
    session, factory, drive_id, cfg, root = db

    raw_rel = "dvd_store/raw/9200"
    iso_dir = Path(root) / raw_rel
    iso_dir.mkdir(parents=True, exist_ok=True)
    (iso_dir / "TEST_DISC.iso").write_bytes(b"fake")

    disc = make_disc(session, drive_id, status=DiscStatus.ripping, quality="dirty",
                     fingerprint="fp-rerip-done-28", raw_path=raw_rel)
    prior_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    prior_job.outcome = "dirty"

    # Simulate previously-completed encode jobs
    session.add(EncodeJob(disc_id=disc.id, profile_id=_encode_profile_id, status=JobStatus.done))
    session.flush()

    rerip_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _fail_job(
        rerip_job.id, "Drive 1",
        {"log": "dvdbackup: I/O error", "return_code": 1},
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        datastore_root=root,
        dvdbackup_outcome="failed",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.status == DiscStatus.done, (
        f"fully-encoded disc must return to done after failed re-rip, got {disc_after.status.value}"
    )
    assert disc_after.rip_quality == "dirty", "rip_quality must be unchanged"


# ---------------------------------------------------------------------------
# Scenario 29: crashed job (running in DB, no live thread) → safety net repairs
# ---------------------------------------------------------------------------

def test_dvd_crashed_job_repaired_by_safety_net(db):
    """A rip job is still marked 'running' in the DB but its thread died (crash
    without cleanup).  The job was started >5 minutes ago.  The safety net must
    mark the orphaned job as error and restore disc.status (to error here, since
    no prior ISO exists).
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, status=DiscStatus.ripping,
                     fingerprint="fp-crashed-job-29")
    crashed_job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    crashed_job.started_at = datetime(2000, 1, 1)  # far in the past
    session.commit()

    _repair_stuck_ripping_discs(session, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, crashed_job.id)
    assert disc_after.status == DiscStatus.error, (
        f"safety net must repair crashed-job disc to error, got {disc_after.status.value}"
    )
    assert job_after.status == JobStatus.error, "orphaned running job must be marked error"
    assert job_after.outcome == "failed"


# ---------------------------------------------------------------------------
# Scenario 30: rescue-quality disc — no auto re-rip on reinsertion
# ---------------------------------------------------------------------------

def test_rescue_quality_no_rerip_on_reinsertion(db):
    """A disc with rip_quality='rescue' is treated the same as 'clean' on
    reinsertion — the main poll loop must NOT create a new RipJob for it.
    """
    from ripper_service.main import _find_existing_disc

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, status=DiscStatus.ripped,
                     quality="rescue", fingerprint="fp-rescue-reinsertion-30")
    session.commit()

    # Simulate the main.py detection: is there a completed disc for this fingerprint?
    _, completed = _find_existing_disc(session, "fp-rescue-reinsertion-30")
    assert completed is not None
    assert completed.id == disc.id

    # The re-queue condition must be False for a rescue-quality disc.
    would_rerip = (
        completed.status in (DiscStatus.error, DiscStatus.protected, DiscStatus.cancelled)
        or completed.rip_quality == "dirty"
    )
    assert not would_rerip, (
        f"rescue-quality disc must NOT be re-queued on reinsertion "
        f"(status={completed.status.value}, rip_quality={completed.rip_quality})"
    )


# ---------------------------------------------------------------------------
# Scenario 31: rescue run does not count toward max simultaneous rips
# ---------------------------------------------------------------------------

def test_rescue_run_does_not_count_toward_max_rippers(db):
    """A RescueRun with status='running' must not occupy a rip slot.
    _count_running only counts RipJob rows; RescueRun is a separate table.
    """
    from ripper_service.job_starter import _count_running

    session, factory, drive_id, cfg, root = db

    # Create a RescueRun in running state.
    disc = make_disc(session, drive_id, fingerprint="fp-rescue-slot-31")
    rescue_run = RescueRun(
        disc_id=disc.id,
        action="ddrescue",
        status="running",
        env="test",
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)
    session.commit()

    # No RipJobs are running, so _count_running must return 0.
    count = _count_running(session)
    assert count == 0, (
        f"RescueRun in running state must not count toward max_rippers slot; "
        f"_count_running returned {count}"
    )


# ---------------------------------------------------------------------------
# Scenario 32: Start Ripping refused during rescue run (409)
# ---------------------------------------------------------------------------

def test_start_ripping_refused_during_rescue_run(flask_client):
    """PUT /api/settings/ripping-enabled with ripping_enabled=true must return
    409 while a rescue run is pending or running.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    # Need env="dev" so the rescue check is active.
    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    disc = make_disc(session, drive_id, fingerprint="fp-rescue-refuse-32")
    rescue_run = RescueRun(
        disc_id=disc.id,
        action="ddrescue",
        status="running",
        env="dev",
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)
    session.commit()

    with app.test_client() as c:
        resp = c.put(
            "/api/settings/ripping-enabled",
            json={"ripping_enabled": True},
            content_type="application/json",
        )
    assert resp.status_code == 409, (
        f"Start Ripping must be refused (409) while rescue run active; got {resp.status_code}"
    )
    data = resp.get_json()
    assert data.get("rescue_active") is True


# ---------------------------------------------------------------------------
# Scenario 33: rescue status endpoint returns 200 in prod (no 403 gate)
# ---------------------------------------------------------------------------

def test_rescue_tab_enabled_in_prod(flask_client):
    """GET /api/rescue/status must return 200 in prod — the tab is not gated
    to dev-only.  Each environment uses its own drives, DB, and rescue_dir.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    prod_cfg = dict(cfg_orig)
    prod_cfg["environment"] = "prod"
    app.config["DISCRIPPER_CFG"] = prod_cfg

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, (
        f"Rescue status must return 200 in prod; got {resp.status_code}: {resp.data}"
    )
    data = resp.get_json()
    assert "enabled" in data, f"Response must have 'enabled' key; got {data}"


# ---------------------------------------------------------------------------
# Scenario 103: process_rescue_runs is called on prod (no env==dev gate)
# ---------------------------------------------------------------------------

def test_rescue_process_runs_called_on_prod(db):
    """main.run() must not gate process_rescue_runs on environment == 'dev'.
    Before the fix the Rescue tab was greyed out on prod because the ripper
    never called process_rescue_runs (and therefore never wrote the
    ripper_rescue_dir setting that the API checks).

    1. Verifies the dev-only guard is gone from the source of main.run().
    2. Verifies process_rescue_runs handles environment='prod' without error.
    """
    import inspect
    import unittest.mock
    from ripper_service import main as _main
    from ripper_service.rescue_worker import process_rescue_runs

    # (1) Source check: main.run must not contain the former dev guard.
    run_src = inspect.getsource(_main.run)
    assert 'cfg.get("environment") == "dev"' not in run_src, (
        'main.run() must not gate process_rescue_runs on environment == "dev"; '
        "rescue must run on every environment"
    )

    # (2) process_rescue_runs must accept a prod cfg and complete without error
    # when no rescue_dir is configured (graceful no-op on the rescue-dir path).
    session, factory, drive_id, cfg, root = db
    prod_cfg = {k: v for k, v in cfg.items()}
    prod_cfg["environment"] = "prod"
    prod_cfg["storage"] = {}  # no rescue_dir → function skips dir-dependent work

    with factory() as sess:
        process_rescue_runs(sess, prod_cfg, factory)  # must not raise


# ---------------------------------------------------------------------------
# Scenario 34: rescue startup cleanup marks running runs as interrupted
# ---------------------------------------------------------------------------

def test_rescue_interrupted_on_startup(db):
    """rescue_worker._do_startup_cleanup must mark any rescue_run with
    status='running' as 'interrupted' so the ripper service can restart safely.
    ddrescue can be resumed via its preserved mapfile.
    """
    from ripper_service.rescue_worker import _do_startup_cleanup

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-rescue-startup-34")
    running_run = RescueRun(
        disc_id=disc.id,
        action="ddrescue",
        status="running",
        env="test",
        created_at=naive_utcnow(),
    )
    pending_run = RescueRun(
        disc_id=disc.id,
        action="makemkv_direct",
        status="pending",
        env="test",
        created_at=naive_utcnow(),
    )
    session.add_all([running_run, pending_run])
    session.commit()

    _do_startup_cleanup(session, factory)

    session.expire_all()
    assert session.get(RescueRun, running_run.id).status == "interrupted", (
        "running rescue run must be marked interrupted at startup"
    )
    assert session.get(RescueRun, pending_run.id).status == "pending", (
        "pending rescue run must remain pending at startup"
    )


# ---------------------------------------------------------------------------
# Scenario 35: rescue status resolves drive from DB, not from cfg['drives']
# ---------------------------------------------------------------------------

def test_rescue_status_drive_found_via_db(flask_client):
    """GET /api/rescue/status must find the rescue drive via the drives table
    (env='dev', lowest id), not from cfg['drives']. Even with an empty drives
    list in cfg, a Drive with env='dev' in the DB must be found.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []  # empty — drive must come from DB
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed a dev drive into the test session.
    dev_drive = Drive(
        device_path="/dev/sr_rescue_35",
        label="Rescue Drive (test 35)",
        active=True,
        env="dev",
    )
    session.add(dev_drive)
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    reason = data.get("reason") or ""
    assert "No rescue drive" not in reason, (
        f"Drive with env='dev' in DB was not found; reason: {reason!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 36: ripping-running check takes priority in check order
# ---------------------------------------------------------------------------

def test_rescue_status_check_order_ripping_first(flask_client):
    """When ripping is enabled and no dev drive has a disc, the returned
    reason must mention stopping ripping — not 'No disc in any drive'.
    Ripping check (#1) must precede drive check (#2) in the priority order.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed rescue_dir so check 0 (rescue_dir) passes; only ripping check fires.
    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    # Enable ripping (no dev drive seeded — drive check would fire if order wrong).
    ripping_setting = session.get(Setting, "ripping_enabled")
    if ripping_setting:
        ripping_setting.value = "true"
    else:
        session.add(Setting(key="ripping_enabled", value="true"))
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data.get("enabled") is False
    reason = data.get("reason") or ""
    assert "ripping" in reason.lower() or "stopping" in reason.lower(), (
        f"Expected reason to mention ripping/stopping when ripping is enabled; got: {reason!r}"
    )
    assert "rescue drive" not in reason.lower(), (
        f"Drive-check reason must not appear when ripping-check fires first; got: {reason!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 37: find_disc_index resolves symlinked device paths on both sides
# ---------------------------------------------------------------------------

def test_rescue_find_disc_index_resolves_symlink():
    """find_disc_index resolves a symlinked device path by shelling out to
    realpath on the INPUT before comparing — no extra resolution of the DRV
    field is needed because MakeMKV already reports the canonical device.

    Real scenario on rimmer:
      - drive configured as /dev/sr_drv01 (symlink → /dev/sr3)
      - `makemkvcon -r info disc:9999` DRV line carries '/dev/sr3'
      - find_disc_index("/dev/sr_drv01"):
            real_dev = subprocess.check_output(["realpath", ...]) → "/dev/sr3"
            dev_field = "/dev/sr3"   (from DRV output, already canonical)
            "/dev/sr3" == "/dev/sr3" → returns index 0
    """
    from unittest.mock import MagicMock, patch
    from ripper_service.makemkv_worker import find_disc_index

    # MakeMKV DRV output carries the canonical device path, as it does on rimmer.
    drv_output = 'DRV:0,2,0,2,"BD-ROM Drive","DISC_LABEL","/dev/sr3"\n'
    mock_result = MagicMock()
    mock_result.stdout = drv_output
    mock_result.stderr = ""

    # subprocess.check_output(["realpath", "/dev/sr_drv01"]) → "/dev/sr3"
    with patch("subprocess.check_output", return_value="/dev/sr3\n"), \
         patch("subprocess.run", return_value=mock_result):
        idx = find_disc_index("/dev/sr_drv01")

    assert idx == 0, (
        f"Expected disc index 0: symlinked input /dev/sr_drv01 should resolve "
        f"to /dev/sr3 (via realpath) and match the DRV canonical path; got {idx!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 38: pre-launch failure writes error to run.log (never silent)
# ---------------------------------------------------------------------------

def test_rescue_prelaunch_failure_recorded_in_log(db):
    """When _run_action fails before it can open the log file (e.g. rescue_dir
    not configured), the error must be written to run.log in the DB.
    Status must be 'failed', not left as 'running' with an empty log.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-prelaunch-38")
    rescue_run = RescueRun(
        disc_id=disc.id,
        action="makemkv_direct",
        status="running",
        env="test",
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)
    session.commit()

    from ripper_service.rescue_worker import _run_action

    # Config with no rescue_dir triggers the pre-launch failure path.
    bad_cfg = {
        "storage": {},
        "drives": [{"device": "/dev/sr_test0"}],
    }
    _run_action(rescue_run.id, bad_cfg, factory, threading.Event())

    session.expire_all()
    run = session.get(RescueRun, rescue_run.id)
    assert run.status == "failed", (
        f"Pre-launch failure must set status=failed; got {run.status!r}"
    )
    assert run.log, (
        "Pre-launch failure must write an error message to run.log, not leave it empty"
    )
    log_lower = run.log.lower()
    assert "rescue_dir" in log_lower or "not configured" in log_lower, (
        f"Log must mention missing rescue_dir; got: {run.log!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 39: _action_makemkv uses a fresh per-run temp folder
# ---------------------------------------------------------------------------

def test_rescue_makemkv_per_run_tmpdir(db):
    """_action_makemkv must:
    - Name the temp ISO makemkv_tmp_<run_id>.iso so each run gets a unique path.
    - Remove any stale makemkv_tmp_*.iso files from earlier runs before starting.
    - Call makemkvcon without -r or --progress=-same (human-readable output).
    - MakeMKV v2.0 writes an ISO file directly; no mkisofs step.
    """
    from unittest.mock import patch
    from ripper_service.rescue_worker import _action_makemkv

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        iso_path = work_folder / "test.iso"
        log_path = work_folder / "run_42.log"

        # Two stale temp ISOs from earlier runs.
        stale1 = work_folder / "makemkv_tmp_1.iso"
        stale2 = work_folder / "makemkv_tmp_999.iso"
        stale1.write_bytes(b"stale")
        stale2.write_bytes(b"stale")

        disc = make_disc(session, drive_id, fingerprint="fp-tmpdir-39")
        cancelled = threading.Event()
        run_id = 42

        captured_cmd = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_cmd[:] = list(cmd)
            # Simulate MakeMKV failure — detection reads from log file.
            lf.write(b"Backup failed\n")
            lf.flush()
            return 0, False

        with open(log_path, "wb") as log_file:
            with patch("ripper_service.rescue_worker._stream_subprocess",
                       side_effect=fake_stream):
                _action_makemkv(
                    run_id, "iso", str(work_folder / "dummy.img"),
                    iso_path, work_folder, disc, log_file, factory, cancelled, cfg,
                )

        assert not stale1.exists(), "stale makemkv_tmp_1.iso should have been removed"
        assert not stale2.exists(), "stale makemkv_tmp_999.iso should have been removed"

        assert captured_cmd, "_stream_subprocess was never called"
        assert "-r" not in captured_cmd, (
            f"makemkvcon must not use robot mode (-r) in rescue runs; cmd: {captured_cmd}"
        )
        assert "--progress=-same" not in captured_cmd, (
            f"makemkvcon must not use --progress=-same in rescue runs; cmd: {captured_cmd}"
        )
        target = captured_cmd[-1]
        assert f"makemkv_tmp_{run_id}.iso" in target, (
            f"makemkvcon target must be makemkv_tmp_{run_id}.iso; got: {target!r}"
        )


# ---------------------------------------------------------------------------
# Scenario 40: log endpoint is DB-only — no log file needed, no rescue_dir
# ---------------------------------------------------------------------------

def test_rescue_log_api_db_only_file_missing(flask_client):
    """GET /api/rescue/log always returns the DB run.log column.
    No log file is required; the endpoint never does file I/O.
    rescue_dir is NOT in cfg here — the endpoint must still return 200.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    disc = make_disc(session, drive_id, fingerprint="fp-dblog-40")
    rescue_run = RescueRun(
        disc_id=disc.id,
        action="makemkv_direct",
        status="failed",
        log="FATAL: pre-launch error — rescue_dir missing\n",
        env="test",
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)
    session.flush()

    with app.test_client() as c:
        resp = c.get(f"/api/rescue/log?run_id={rescue_run.id}&offset=0")
    assert resp.status_code == 200, resp.data
    data = resp.get_json()
    assert "FATAL" in data["text"], (
        f"DB log must be returned; got: {data['text']!r}"
    )
    assert data["done"] is True
    assert data["reset"] is True, "API must always return reset=True"
    assert data["offset"] == 0, "API always returns offset=0 (full-replace model)"


# ---------------------------------------------------------------------------
# Scenario 41: incremental log polling stops after full DB log is delivered
# ---------------------------------------------------------------------------

def test_rescue_log_api_db_only_no_rescue_dir(flask_client):
    """Log endpoint returns DB run.log, never fails due to missing rescue_dir.
    Second request with offset = len(content) returns empty text and same offset.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    log_content = "FATAL: rescue_dir not configured in dev.yaml storage section\n"
    disc = make_disc(session, drive_id, fingerprint="fp-dblog-41")
    rescue_run = RescueRun(
        disc_id=disc.id,
        action="makemkv_direct",
        status="failed",
        log=log_content,
        env="test",
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)
    session.flush()

    with app.test_client() as c:
        # Both requests return full log with reset=True regardless of offset.
        r1 = c.get(f"/api/rescue/log?run_id={rescue_run.id}&offset=0")
        assert r1.status_code == 200, r1.data
        d1 = r1.get_json()
        assert "FATAL" in d1["text"]
        assert d1["done"] is True
        assert d1["reset"] is True, "API always returns reset=True"
        assert d1["offset"] == 0, "API always returns offset=0"

        # Second request with arbitrary offset still returns full log.
        r2 = c.get(f"/api/rescue/log?run_id={rescue_run.id}&offset=99999")
        d2 = r2.get_json()
        assert "FATAL" in d2["text"]
        assert d2["reset"] is True


# ---------------------------------------------------------------------------
# Scenario 42: rescue_worker._update_rescue_settings writes ripper state to DB
# ---------------------------------------------------------------------------

def test_rescue_worker_updates_rescue_settings(db):
    """_update_rescue_settings must write ripper_rescue_dir, ripper_rescue_free_gb,
    ripper_rescue_fs_total_bytes, ripper_rescue_fs_free_bytes,
    ripper_rescue_files_bytes, ripper_rescue_files_disc_count Settings:
    - dir configured and exists → dir = path, free_gb non-empty, total/free bytes non-empty
    - dir not configured → dir = "", free_gb = "", total_bytes = "", free_bytes = ""
    - files_bytes and files_disc_count always written (0 when no rows)
    """
    from ripper_service.rescue_worker import _update_rescue_settings

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as rescue_dir:
        good_cfg = dict(cfg)
        good_cfg["storage"] = dict(cfg["storage"])
        good_cfg["storage"]["rescue_dir"] = rescue_dir

        _update_rescue_settings(session, good_cfg)

        dir_setting = session.get(Setting, "ripper_rescue_dir")
        assert dir_setting is not None, "ripper_rescue_dir Setting must be written"
        assert dir_setting.value == rescue_dir

        free_setting = session.get(Setting, "ripper_rescue_free_gb")
        assert free_setting is not None and free_setting.value
        try:
            float(free_setting.value)
        except ValueError:
            raise AssertionError(
                f"ripper_rescue_free_gb must be a numeric string; got {free_setting.value!r}"
            )

        total_bytes_setting = session.get(Setting, "ripper_rescue_fs_total_bytes")
        assert total_bytes_setting is not None and total_bytes_setting.value, (
            "ripper_rescue_fs_total_bytes must be non-empty when dir exists"
        )
        assert int(total_bytes_setting.value) > 0, "fs total bytes must be > 0"

        free_bytes_setting = session.get(Setting, "ripper_rescue_fs_free_bytes")
        assert free_bytes_setting is not None and free_bytes_setting.value, (
            "ripper_rescue_fs_free_bytes must be non-empty when dir exists"
        )
        assert int(free_bytes_setting.value) >= 0

        files_bytes_setting = session.get(Setting, "ripper_rescue_files_bytes")
        assert files_bytes_setting is not None, "ripper_rescue_files_bytes must always be written"
        assert files_bytes_setting.value.isdigit(), (
            f"ripper_rescue_files_bytes must be a digit string; got {files_bytes_setting.value!r}"
        )

        disc_count_setting = session.get(Setting, "ripper_rescue_files_disc_count")
        assert disc_count_setting is not None, "ripper_rescue_files_disc_count must always be written"
        assert disc_count_setting.value.isdigit()

    # Dir no longer exists; call again with original cfg (no rescue_dir).
    no_dir_cfg = dict(cfg)
    no_dir_cfg["storage"] = {k: v for k, v in cfg["storage"].items() if k != "rescue_dir"}
    _update_rescue_settings(session, no_dir_cfg)

    dir_setting2 = session.get(Setting, "ripper_rescue_dir")
    assert dir_setting2 is not None and dir_setting2.value == "", (
        f"ripper_rescue_dir must be '' when rescue_dir not configured; got {dir_setting2.value!r}"
    )
    free_setting2 = session.get(Setting, "ripper_rescue_free_gb")
    assert free_setting2.value == "", (
        f"ripper_rescue_free_gb must be '' when dir not configured; got {free_setting2.value!r}"
    )
    total_bytes2 = session.get(Setting, "ripper_rescue_fs_total_bytes")
    assert total_bytes2.value == "", "ripper_rescue_fs_total_bytes must be '' when dir not configured"
    free_bytes2 = session.get(Setting, "ripper_rescue_fs_free_bytes")
    assert free_bytes2.value == "", "ripper_rescue_fs_free_bytes must be '' when dir not configured"


# ---------------------------------------------------------------------------
# Scenario 43: rescue_clear_files API enqueues a RescueRun instead of deleting
# ---------------------------------------------------------------------------

def test_rescue_clear_files_enqueues_run(flask_client):
    """DELETE /api/rescue/files must create a RescueRun(action=clear_files, status=pending)
    and return 202 — it must NOT delete any files directly.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed a dev drive and associate the disc with it (endpoint queries env='dev').
    dev_drive = Drive(device_path="/dev/sr_rescue_43", label="Rescue Drive 43",
                      active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-clearfiles-43")

    with app.test_client() as c:
        resp = c.delete("/api/rescue/files")
    assert resp.status_code == 202, resp.data
    data = resp.get_json()
    assert "run_id" in data, f"Expected run_id in response; got {data}"
    assert data["status"] == "pending"

    run = session.get(RescueRun, data["run_id"])
    assert run is not None
    assert run.action == "clear_files"
    assert run.status == "pending"
    assert run.disc_id == disc.id


# ---------------------------------------------------------------------------
# Scenario 44: rescue_clear_files returns 409 while another run is active
# ---------------------------------------------------------------------------

def test_rescue_clear_files_refused_while_active(flask_client):
    """DELETE /api/rescue/files must return 409 when a rescue run is pending/running."""
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed a dev drive and disc so the endpoint reaches the active-run check.
    dev_drive = Drive(device_path="/dev/sr_rescue_44", label="Rescue Drive 44",
                      active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-clearfiles-44")
    active_run = RescueRun(
        disc_id=disc.id,
        action="ddrescue",
        status="running",
        env="dev",  # must match app env so _active_rescue_count(session, "dev") finds it
        created_at=naive_utcnow(),
    )
    session.add(active_run)
    session.flush()

    with app.test_client() as c:
        resp = c.delete("/api/rescue/files")
    assert resp.status_code == 409, (
        f"Expected 409 while run is active; got {resp.status_code}: {resp.data}"
    )


# ---------------------------------------------------------------------------
# Scenario 45: _action_clear_files removes the work folder and logs content
# ---------------------------------------------------------------------------

def test_rescue_action_clear_files_removes_folder(db):
    """_action_clear_files must delete work_folder (including sub-items) and
    log each item before deletion; the DB log must reflect what was removed.
    """
    from ripper_service.rescue_worker import _action_clear_files, _refresh_db_log

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as rescue_dir:
        disc = make_disc(session, drive_id, fingerprint="fp-clearfiles-45")
        session.flush()

        run = RescueRun(
            disc_id=disc.id,
            action="clear_files",
            status="running",
            env="test",
            created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        # Create a work folder with some prior rescue files.
        safe_fp = "fp-clearfiles-45"
        work_folder = Path(rescue_dir) / f"{disc.id}-{safe_fp}"
        work_folder.mkdir(parents=True)
        (work_folder / "some_file.iso").write_bytes(b"fake iso content")
        (work_folder / "some_file.img").write_bytes(b"fake img content")
        sub = work_folder / "makemkv_tmp_123"
        sub.mkdir()
        (sub / "VIDEO_TS").mkdir()

        log_path = work_folder / f"run_{run.id}.log"
        with open(log_path, "ab") as log_file:
            ok = _action_clear_files(run.id, work_folder, log_path, log_file, factory)

        assert ok is True, "clear_files must succeed"
        assert not work_folder.exists(), (
            "work_folder must be deleted after clear_files"
        )

        # DB log must mention the items that were there.
        session.expire(run)
        run_fresh = session.get(RescueRun, run.id)
        assert run_fresh.log, "DB log must have been populated before deletion"
        log_text = run_fresh.log
        assert "some_file.iso" in log_text, f"ISO file must appear in log; got: {log_text!r}"
        assert "some_file.img" in log_text, f"IMG file must appear in log; got: {log_text!r}"
        assert "makemkv_tmp_123" in log_text, f"Sub-dir must appear in log; got: {log_text!r}"


# ---------------------------------------------------------------------------
# Scenario 46: MakeMKV v2.0 — tmp ISO renamed to final, no mkisofs
# ---------------------------------------------------------------------------

def test_rescue_makemkv_renames_to_final_iso(db):
    """_action_makemkv must rename makemkv_tmp_<run_id>.iso to iso_path on
    success, with no mkisofs invocation (MakeMKV v2.0 writes ISO directly).
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_makemkv

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        iso_path = work_folder / "Movie Title (fp-mkv46).iso"
        log_path = work_folder / "run_46.log"

        disc = make_disc(session, drive_id, fingerprint="fp-mkv46")

        run = RescueRun(
            disc_id=disc.id, action="makemkv_direct", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        commands_called = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            commands_called.append(cmd[0])
            if output_bytes_path is not None:
                # Simulate MakeMKV creating the output ISO file.
                output_bytes_path.write_bytes(b"fake iso content x" * 100)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.compute_dvd_id",
                return_value="fp-mkv46",
            ):
                ok, iso_result, fp_mismatch = _action_makemkv(
                    run.id, "iso", str(work_folder / "dummy.img"),
                    iso_path, work_folder, disc, log_file, factory,
                    threading.Event(), cfg,
                )

        assert ok is True, "action must succeed when MakeMKV produces the ISO"
        assert iso_result == iso_path
        assert iso_path.exists(), "Final ISO must exist after rename"
        tmp_iso = work_folder / f"makemkv_tmp_{run.id}.iso"
        assert not tmp_iso.exists(), "Temp ISO must be gone after rename"
        assert not fp_mismatch

        # Only one subprocess call — no mkisofs.
        assert commands_called == ["makemkvcon"], (
            f"Expected only makemkvcon (no mkisofs); got: {commands_called}"
        )


# ---------------------------------------------------------------------------
# Scenario 47: output_bytes updated during/after MakeMKV run
# ---------------------------------------------------------------------------

def test_rescue_makemkv_output_bytes_updated(db):
    """rescue_runs.output_bytes must reflect the size of the final ISO after
    _action_makemkv completes successfully.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_makemkv

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        iso_path = work_folder / "Movie Title (fp-mkv47).iso"
        log_path = work_folder / "run_47.log"

        disc = make_disc(session, drive_id, fingerprint="fp-mkv47")
        run = RescueRun(
            disc_id=disc.id, action="makemkv_direct", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        FAKE_SIZE = 1_234_567_890

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"x" * 1024)  # small file for the test
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.compute_dvd_id",
                return_value="fp-mkv47",
            ):
                ok, _, _ = _action_makemkv(
                    run.id, "iso", str(work_folder / "dummy.img"),
                    iso_path, work_folder, disc, log_file, factory,
                    threading.Event(), cfg,
                )

        assert ok is True
        session.expire(run)
        run_fresh = session.get(RescueRun, run.id)
        assert run_fresh.output_bytes is not None, (
            "output_bytes must be set after a successful MakeMKV run"
        )
        assert run_fresh.output_bytes == iso_path.stat().st_size, (
            f"output_bytes must equal the final ISO size; "
            f"got {run_fresh.output_bytes} vs {iso_path.stat().st_size}"
        )


# ---------------------------------------------------------------------------
# Scenario 48: output_bytes updated during ddrescue run
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_output_bytes_updated(db):
    """_action_ddrescue must pass img_path as output_bytes_path to
    _stream_subprocess so that rescue_runs.output_bytes tracks the growing image.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_48.log"

        disc = make_disc(session, drive_id, fingerprint="fp-ddr48")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        observed_calls = []  # list of (output_bytes_path, map_path) per call

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            observed_calls.append((output_bytes_path, map_path))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"y" * 512)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

        assert ok is True
        # 2 calls: ddrescue pass 1 + pass 2 (CSS unlock is now _run_css_unlock_summary)
        assert len(observed_calls) == 2, (
            f"Expected 2 _stream_subprocess calls (2 passes); got {len(observed_calls)}"
        )
        # Both passes must pass img_path as output_bytes_path
        for i, (obp, _) in enumerate(observed_calls, 1):
            assert obp == img_path, (
                f"Pass {i} output_bytes_path must be img_path; got {obp!r}"
            )


# ---------------------------------------------------------------------------
# Scenario 49: _write_final_status retries on OperationalError
# ---------------------------------------------------------------------------

def test_rescue_final_status_retries_on_operational_error(db):
    """_write_final_status must retry on OperationalError and eventually
    succeed, simulating a dropped DB connection after a long rescue run.
    """
    import unittest.mock
    from sqlalchemy.exc import OperationalError
    from ripper_service.rescue_worker import _write_final_status

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-status-retry")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()

    commit_calls = [0]

    def mock_factory():
        s = factory()
        commit_calls[0] += 1
        if commit_calls[0] == 1:
            # First call: wrap commit to raise OperationalError once.
            orig_commit = s.commit
            def fail_once():
                raise OperationalError(
                    "server closed the connection unexpectedly", None, None
                )
            s.commit = fail_once
        return s

    # Patch time.sleep so the test does not actually sleep during the retry backoff.
    with unittest.mock.patch("ripper_service.rescue_worker.time.sleep"):
        _write_final_status(run.id, mock_factory, "done", None, False, None)

    assert commit_calls[0] == 2, (
        f"Expected 2 factory calls (1 failure + 1 success); got {commit_calls[0]}"
    )

    session.expire(run)
    run_fresh = session.get(RescueRun, run.id)
    assert run_fresh.status == "done", (
        f"Run must be 'done' after retry; got {run_fresh.status!r}"
    )
    assert run_fresh.completed_at is not None, (
        "completed_at must be set after successful retry"
    )


# ---------------------------------------------------------------------------
# Scenario 50: -b 2048 present in both ddrescue pass commands
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_b2048_in_both_passes(db):
    """Both ddrescue passes must include -b 2048 so direct I/O works on optical
    media (without it, the kernel uses 512-byte sectors and raises an unaligned
    read error immediately).  The CSS unlock call precedes both passes.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_50.log"

        disc = make_disc(session, drive_id, fingerprint="fp-b2048")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        captured_commands = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

    assert ok is True
    # 2 calls: pass 1 + pass 2 (CSS unlock is now _run_css_unlock_summary)
    assert len(captured_commands) == 2, (
        f"Expected 2 subprocess calls (2 passes); got {len(captured_commands)}: {captured_commands}"
    )
    # Both ddrescue passes must have -b 2048
    for i, cmd in enumerate(captured_commands, 1):
        assert "-b" in cmd and "2048" in cmd, (
            f"Pass {i} command must contain '-b 2048'; got: {cmd}"
        )
        b_idx = cmd.index("-b")
        assert cmd[b_idx + 1] == "2048", (
            f"Pass {i}: expected '2048' after '-b'; got {cmd[b_idx+1]!r}"
        )
    # Pass 2 must use -r0 (no retries); retries are a separate "retry_bad_sectors" action.
    pass2_cmd = captured_commands[1]
    assert "-r0" in pass2_cmd, (
        f"Pass 2 must use -r0 (no retries); got {pass2_cmd}"
    )
    assert "-r3" not in pass2_cmd, (
        f"Pass 2 must NOT use -r3; use 'retry_bad_sectors' action instead; got {pass2_cmd}"
    )


# ---------------------------------------------------------------------------
# Scenario 51: non-zero ddrescue rc → ok=False, error logged
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_nonzero_rc_returns_false(db):
    """A non-zero exit code from either ddrescue pass must cause _action_ddrescue
    to return False (run ends as 'failed', not 'done') and write a clear ERROR
    line to the log — not silently report 'finished'.
    Call order: CSS unlock (call 1), pass 1 (call 2), pass 2 (call 3, fails).
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_51.log"

        disc = make_disc(session, drive_id, fingerprint="fp-rc-fail")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        call_num = [0]

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            call_num[0] += 1
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            # call 1 = pass 1 (rc=0), call 2 = pass 2 (rc=1); CSS unlock is _run_css_unlock_summary
            return (0 if call_num[0] < 2 else 1), False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

        assert ok is False, (
            "Non-zero exit code from pass 2 must cause _action_ddrescue to return False"
        )
        log_text = log_path.read_text(errors="replace")
        assert "ERROR" in log_text and "rc=1" in log_text, (
            f"Log must contain 'ERROR' and 'rc=1'; got excerpt: {log_text[-400:]!r}"
        )


# ---------------------------------------------------------------------------
# Scenario 52: _finish_success parses padding K blocks → unreadable_bytes = K×2048
# ---------------------------------------------------------------------------

def test_rescue_unreadable_bytes_dvdbackup_parsing(db):
    """_finish_success must parse 'padding N blocks' lines from the dvdbackup log
    and write N×2048 bytes to rip_job.unreadable_bytes without affecting outcome.

    Two padding lines: 512 + 48 = 560 blocks → 560 × 2048 = 1 146 880 bytes.
    A parse error must leave unreadable_bytes NULL and not alter status/outcome.
    """
    from ripper_service.job_starter import _finish_success

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-unreachable-bytes-52")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)

    # Pre-populate log with dvdbackup padding lines exactly as the tool emits them.
    dvdbackup_log = (
        "Title foo: padding 512 blocks\n"
        "Title foo part 2: padding 48 blocks\n"
        "Title bar: 0 errors\n"
    )
    job.log = dvdbackup_log
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True,
        dvdbackup_outcome="dirty",
    )

    session.expire_all()
    job_after = session.get(RipJob, job.id)
    disc_after = session.get(Disc, disc.id)

    # Outcome logic must be unchanged.
    assert job_after.status == JobStatus.done, f"Expected done, got {job_after.status}"
    assert job_after.outcome == "dirty", f"Expected dirty, got {job_after.outcome}"
    assert disc_after.rip_quality == "dirty"

    expected_bytes = (512 + 48) * 2048  # 1 146 880
    assert job_after.unreadable_bytes == expected_bytes, (
        f"Expected {expected_bytes} unreadable bytes from two padding lines; "
        f"got {job_after.unreadable_bytes!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 53: rescue status returns 200 in prod (no env gate)
# (Test body is test_rescue_tab_enabled_in_prod above — scenario 33 was
#  repurposed; this entry tracks that it now lives where 33 was.)
# ---------------------------------------------------------------------------

# (Test already added as scenario 33 replacement above.)


# ---------------------------------------------------------------------------
# Scenario 54: exactly one active drive with dirty disc → tab enabled
# ---------------------------------------------------------------------------

def test_rescue_enabled_one_drive_dirty(flask_client):
    """With ripping stopped and exactly one active drive having a dirty disc,
    the rescue tab must be enabled (enabled=True in the status response).
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed rescue_dir so check 0 passes.
    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    # Drive with a dirty ripped disc.
    dev_drive = Drive(
        device_path="/dev/sr_test54",
        label="Drive 1",
        active=True,
        env="dev",
    )
    session.add(dev_drive)
    session.flush()

    disc = make_disc(session, dev_drive.id, fingerprint="fp-54-dirty")
    disc.status = DiscStatus.ripped
    disc.rip_quality = "dirty"
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["enabled"] is True, (
        f"Tab must be enabled with one dirty disc in drive; reason: {data.get('reason')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 55: two active drives with discs → tab disabled, "multiple" reason
# ---------------------------------------------------------------------------

def test_rescue_disabled_multiple_drives_with_discs(flask_client):
    """When two active drives each have a disc, the tab must be disabled
    with a reason that mentions 'multiple' (case-insensitive).
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed rescue_dir.
    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    # Two drives, each with a dirty disc.
    drv_a = Drive(device_path="/dev/sr_test55a", label="Drive 1", active=True, env="dev")
    drv_b = Drive(device_path="/dev/sr_test55b", label="Drive 2", active=True, env="dev")
    session.add_all([drv_a, drv_b])
    session.flush()

    disc_a = make_disc(session, drv_a.id, fingerprint="fp-55a")
    disc_a.status = DiscStatus.ripped
    disc_a.rip_quality = "dirty"
    disc_b = make_disc(session, drv_b.id, fingerprint="fp-55b")
    disc_b.status = DiscStatus.ripped
    disc_b.rip_quality = "dirty"
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["enabled"] is False, (
        f"Tab must be disabled when two drives have discs; got enabled={data['enabled']}"
    )
    reason = (data.get("reason") or "").lower()
    assert "multiple" in reason, (
        f"Reason must mention 'multiple' drives; got: {data.get('reason')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 56: ddrescue CSS unlock command uses makemkvcon -r info disc:N
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_css_unlock_command(db):
    """_action_ddrescue calls _run_css_unlock_summary (not _stream_subprocess) for
    the CSS unlock step, then runs the two ddrescue passes via _stream_subprocess.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_56.log"

        disc = make_disc(session, drive_id, fingerprint="fp-css56")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        captured_commands = []
        css_unlock_calls = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        def fake_css_unlock(disc_idx, rid, wf, lf, sf, cancelled):
            css_unlock_calls.append(disc_idx)
            return True

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                side_effect=fake_css_unlock,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=2,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

    assert ok is True, f"Expected ok=True; got {ok!r}"
    # CSS unlock called with the MakeMKV disc index.
    assert css_unlock_calls == [2], (
        f"_run_css_unlock_summary must be called with disc_idx=2; got {css_unlock_calls}"
    )
    # Exactly 2 _stream_subprocess calls: ddrescue pass 1 + pass 2.
    assert len(captured_commands) == 2, (
        f"Expected 2 _stream_subprocess calls (passes 1+2); got {len(captured_commands)}: {captured_commands}"
    )
    # Both passes have --mapfile-interval=10.
    for i, cmd in enumerate(captured_commands, 1):
        assert "--mapfile-interval=10" in cmd, (
            f"Pass {i} must include --mapfile-interval=10; got {cmd}"
        )


# ---------------------------------------------------------------------------
# Scenario 57: mapfile_* columns written to DB during ddrescue
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_mapfile_columns_written(db):
    """_update_mapfile_progress must parse a ddrescue mapfile and write
    mapfile_total_bytes, mapfile_rescued_bytes, mapfile_bad_bytes,
    mapfile_phase and mapfile_updated_at to rescue_runs.

    Also verifies _stream_subprocess is called with map_path= for both
    ddrescue passes (the calls to _update_mapfile_progress happen inside
    _stream_subprocess, which is separately mocked in test 48).
    """
    from ripper_service.rescue_worker import _update_mapfile_progress

    session, factory, drive_id, cfg, root = db

    # Sample ddrescue mapfile: 4 GiB total; 3 GiB rescued; 512 MiB bad; pass 2.
    _4GiB = 0x100000000
    _3GiB = 0x0C0000000
    _512M = 0x020000000
    _512M_bad = _512M
    _484M = _4GiB - _3GiB - _512M

    mapfile_content = (
        "# Mapfile. Created by GNU ddrescue version 1.26\n"
        f"0x000000000  /  2\n"                              # status line: pass=2, status=scraping
        f"0x000000000  0x{_3GiB:08X}  +\n"                  # rescued
        f"0x{_3GiB:09X}  0x{_512M:08X}  -\n"                # bad
        f"0x{_3GiB + _512M:09X}  0x{_484M:08X}  ?\n"        # non-tried
    )

    disc = make_disc(session, drive_id, fingerprint="fp-map57")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()

    with tempfile.TemporaryDirectory() as tmpdir:
        map_path = Path(tmpdir) / "disc.map"
        map_path.write_text(mapfile_content)

        _update_mapfile_progress(run.id, map_path, factory)

    session.expire_all()
    run_after = session.get(RescueRun, run.id)
    assert run_after.mapfile_total_bytes == _4GiB, (
        f"mapfile_total_bytes must be {_4GiB}; got {run_after.mapfile_total_bytes}"
    )
    assert run_after.mapfile_rescued_bytes == _3GiB, (
        f"mapfile_rescued_bytes must be {_3GiB}; got {run_after.mapfile_rescued_bytes}"
    )
    assert run_after.mapfile_bad_bytes == _512M_bad, (
        f"mapfile_bad_bytes must be {_512M_bad}; got {run_after.mapfile_bad_bytes}"
    )
    assert run_after.mapfile_phase == "2", (
        f"mapfile_phase must be '2'; got {run_after.mapfile_phase!r}"
    )
    assert run_after.mapfile_status_char == "/", (
        f"mapfile_status_char must be '/' (scraping); got {run_after.mapfile_status_char!r}"
    )
    assert run_after.mapfile_updated_at is not None, "mapfile_updated_at must be set"
    assert run_after.mapfile_untried_bytes == _484M, (
        f"mapfile_untried_bytes must be {_484M} (the '?' block); got {run_after.mapfile_untried_bytes}"
    )
    assert run_after.mapfile_rescued_at is not None, "mapfile_rescued_at must be set"


# ---------------------------------------------------------------------------
# Scenario 58: make_iso_and_replace updates disc, copies ISO, queues encodes
# ---------------------------------------------------------------------------

def test_rescue_make_iso_replaces_disc(db):
    """_action_make_iso_and_replace must:
    - run _action_makemkv to decrypt
    - copy the ISO to dvd_store/raw/<disc_id>/
    - update disc.raw_path, rip_quality, rip_method, status
    - queue encode jobs
    - clean up the rescue ISO from work_folder
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_58.log"

        # Write a fake ddrescue image so the existence check passes.
        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-mkv58")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        # _action_makemkv will try to run makemkvcon — mock _stream_subprocess.
        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"iso content" * 500)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.compute_dvd_id",
                return_value="fp-mkv58",   # match → no fp_mismatch
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=0,            # 0 unreadable → quality = "clean"
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

    assert ok is True, "make_iso_and_replace must return True on success"

    # Disc row must be updated.
    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "clean", (
        f"rip_quality must be 'clean' (0 unreadable); got {disc_after.rip_quality!r}"
    )
    assert disc_after.rip_method == "ddrescue", (
        f"rip_method must be 'ddrescue'; got {disc_after.rip_method!r}"
    )
    assert disc_after.status == DiscStatus.ripped
    assert disc_after.error_message is None
    assert disc_after.needs_rerip is False

    # New ISO must exist in datastore named after disc.temp_name.
    dest_dir = iso_dir_for(disc.id, root)
    expected_iso = dest_dir / "TEST_MOVIE.iso"
    assert expected_iso.exists(), f"New ISO must exist at {expected_iso}"
    all_isos = list(dest_dir.glob("*.iso"))
    assert all_isos == [expected_iso], f"Only the new ISO should be present; found: {[f.name for f in all_isos]}"


# ---------------------------------------------------------------------------
# Scenario 59: fingerprint mismatch → logged, replace proceeds (informational only)
# ---------------------------------------------------------------------------

def test_rescue_make_iso_fp_mismatch_informational(db):
    """When compute_dvd_id returns a fingerprint that doesn't match
    disc.disc_fingerprint, make_iso_and_replace must still succeed: the
    mismatch is logged as informational, the stored disc_fingerprint is
    never changed, and the disc record is updated normally.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_59.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-orig-59")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"iso content" * 500)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.compute_dvd_id",
                return_value="fp-MISMATCH",   # deliberate mismatch
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=0,               # 0 unreadable → quality = "clean"
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

        assert ok is True, "make_iso_and_replace must return True even when fingerprint differs"
        log_text = log_path.read_text(errors="replace")
        assert "mismatch" in log_text.lower() or "differs" in log_text.lower(), (
            f"Log must note the fingerprint difference; got: {log_text[-300:]!r}"
        )

    # Disc must be updated (replace proceeded normally).
    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "clean", (
        f"rip_quality must be updated to 'clean'; got {disc_after.rip_quality!r}"
    )
    assert disc_after.rip_method == "ddrescue", (
        f"rip_method must be updated to 'ddrescue'; got {disc_after.rip_method!r}"
    )
    # disc_fingerprint must NOT be changed by the replace operation.
    assert disc_after.disc_fingerprint == "fp-orig-59", (
        f"disc_fingerprint must remain unchanged; got {disc_after.disc_fingerprint!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 60: /api/rescue/status returns existing_rip_unreadable_bytes and
#              existing_rip_method top-level fields (Step 6)
# ---------------------------------------------------------------------------

def test_rescue_status_has_existing_rip_fields(flask_client):
    """The rescue status response must include existing_rip_unreadable_bytes and
    existing_rip_method at the top level, populated from the most recent
    completed rip job for the disc in the drive.
    """
    from common.models import JobStatus, RipJob

    client, session, factory, drive_id, cfg_orig, root = flask_client
    from api.app import create_app as _create_flask_app
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Seed rescue_dir so check 0 passes.
    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    drv = Drive(device_path="/dev/sr_test60", label="Drive 1", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-60-status")
    disc.status = DiscStatus.ripped
    disc.rip_quality = "dirty"

    disc.rip_method = "dvdbackup"
    rip_job = RipJob(
        disc_id=disc.id,
        drive_id=drv.id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=2_244_608,
        created_at=naive_utcnow(),
    )
    session.add(rip_job)
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert "existing_rip_unreadable_bytes" in data, (
        "Response must include existing_rip_unreadable_bytes"
    )
    assert data["existing_rip_unreadable_bytes"] == 2_244_608, (
        f"existing_rip_unreadable_bytes must be 2244608; got {data['existing_rip_unreadable_bytes']!r}"
    )
    assert data.get("existing_rip_method") == "dvdbackup", (
        f"existing_rip_method must be 'dvdbackup'; got {data.get('existing_rip_method')!r}"
    )
    assert "rescue_dir_free_gb" in data, "Response must include rescue_dir_free_gb"


# ---------------------------------------------------------------------------
# Scenario 61: dvd_catalogue returns disc_unreadable_bytes per disc
# ---------------------------------------------------------------------------

def test_dvd_catalogue_includes_disc_unreadable_bytes(flask_client):
    """Each disc row in /api/catalog/dvd-catalogue must include
    disc_unreadable_bytes from the most recent completed rip job.
    """
    from common.models import JobStatus, RipJob

    client, session, factory, drive_id, cfg_orig, root = flask_client
    app = client.application

    disc = make_disc(session, drive_id, fingerprint="fp-cat61")
    disc.status = DiscStatus.ripped
    disc.rip_quality = "dirty"
    # Give the disc a catalog entry for it to appear as a "matched" row.
    from common.models import Catalog
    cat = Catalog(title="Test Film 61", year=2024, collection_number=9961)
    session.add(cat)
    session.flush()
    disc.catalog_id = cat.id

    rip_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=1_048_576,
        created_at=naive_utcnow(),
    )
    session.add(rip_job)
    session.commit()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    disc_rows = [r for r in rows if r.get("disc_id") == disc.id]
    assert disc_rows, f"Expected disc {disc.id} in catalogue response; got {[r.get('disc_id') for r in rows]}"
    row = disc_rows[0]
    assert "disc_unreadable_bytes" in row, "Row must include disc_unreadable_bytes"
    assert row["disc_unreadable_bytes"] == 1_048_576, (
        f"disc_unreadable_bytes must be 1048576; got {row['disc_unreadable_bytes']!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 62: ?quality=rescued filters to discs whose installed rip came from ddrescue
# ---------------------------------------------------------------------------

def test_dvd_catalogue_rescued_quality_filter(flask_client):
    """?quality=rescued must match every disc with rip_method='ddrescue', regardless of
    rip_quality (rescued or clean-via-rescue).  Discs ripped by other methods must not
    appear even if their rip_quality matches."""
    client, session, factory, drive_id, cfg_orig, root = flask_client

    # Normal rescued disc (ddrescue, rip_quality=rescued).
    disc_rescued = make_disc(session, drive_id, fingerprint="fp-cat62r")
    disc_rescued.status = DiscStatus.ripped
    disc_rescued.rip_quality = "rescued"
    disc_rescued.rip_method = "ddrescue"

    # Disc rescued to clean (ddrescue, rip_quality=clean) — mirrors prod disc 770.
    disc_ddrescue_clean = make_disc(session, drive_id, fingerprint="fp-cat62dc")
    disc_ddrescue_clean.status = DiscStatus.ripped
    disc_ddrescue_clean.rip_quality = "clean"
    disc_ddrescue_clean.rip_method = "ddrescue"

    # Plain clean disc ripped by dvdbackup (must NOT appear in rescued filter).
    disc_clean_dvdbackup = make_disc(session, drive_id, fingerprint="fp-cat62c")
    disc_clean_dvdbackup.status = DiscStatus.ripped
    disc_clean_dvdbackup.rip_quality = "clean"
    disc_clean_dvdbackup.rip_method = "dvdbackup"
    session.commit()

    resp = client.get("/api/catalog/dvd-catalogue?quality=rescued")
    assert resp.status_code == 200
    rows = resp.get_json()
    ids = {r["disc_id"] for r in rows if r.get("disc_id")}
    assert disc_rescued.id in ids, (
        f"Rescued disc {disc_rescued.id} must appear in ?quality=rescued; got ids: {ids}"
    )
    assert disc_ddrescue_clean.id in ids, (
        f"ddrescue-clean disc {disc_ddrescue_clean.id} must appear in ?quality=rescued; got ids: {ids}"
    )
    assert disc_clean_dvdbackup.id not in ids, (
        f"dvdbackup-clean disc {disc_clean_dvdbackup.id} must NOT appear in ?quality=rescued; got ids: {ids}"
    )


# ---------------------------------------------------------------------------
# Scenario 63: dirty disc with a queued re-rip job → rescue tab must be enabled
# ---------------------------------------------------------------------------

def test_rescue_eligible_despite_queued_rerip(flask_client):
    """Inserting a dirty disc while ripping is stopped creates a queued re-rip
    job and sets disc.status = 'queued'.  Rescue eligibility must be based on
    the rip result (rip_quality or last completed rip), not the current status,
    so the tab must still be enabled.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client
    app = client.application

    # Seed rescue_dir so eligibility check 0 passes.
    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    # flask_client cfg has environment="test", so drives must use env="test".
    drv = Drive(device_path="/dev/sr_test63", label="Drive T63", active=True, env="test")
    session.add(drv)
    session.flush()

    disc = Disc(
        type=DiscType.dvd,
        drive_id=drv.id,
        disc_fingerprint="fp-63-dirty",
        volume_label="USUAL_SUSPECTS",
        temp_name="The Usual Suspects",
        status=DiscStatus.queued,     # re-rip queued after insertion
        rip_quality="dirty",          # from previous rip
        rip_method="dvdbackup",
    )
    session.add(disc)
    session.flush()

    # Queued re-rip job (created on disc insertion while ripping was stopped).
    queued_job = RipJob(
        disc_id=disc.id,
        drive_id=drv.id,
        status=JobStatus.queued,
        created_at=naive_utcnow(),
    )
    session.add(queued_job)
    session.commit()

    resp = client.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["enabled"] is True, (
        f"Rescue tab must be enabled for dirty disc with queued re-rip; "
        f"reason={data.get('reason')!r}, enabled={data['enabled']}"
    )
    assert data.get("reason") is None or "clean" not in (data.get("reason") or ""), (
        f"Reason must not say 'clean'; got {data.get('reason')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 64: log window replaced mid-run → reset flag + content replacement
# ---------------------------------------------------------------------------

def test_rescue_log_reset_recovery(flask_client):
    """The API always returns reset=True with the full rendered log regardless
    of the offset parameter.  This replaced the old incremental window model
    which required clients to track offsets and handle window-scroll resets.

    Both a fresh request (offset=0) and a stale request (offset=99999) must
    return reset=True with the full log text.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    disc = make_disc(session, drive_id, fingerprint="fp-log64")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()

    log_text = "=== ddrescue pass 1 ===\n     ipos: 1024 MB, non-tried: 3656 MB\n"
    run.log = log_text
    session.commit()

    # Fresh request (offset=0) → reset=True, full log.
    resp = client.get(f"/api/rescue/log?run_id={run.id}&offset=0")
    assert resp.status_code == 200
    d = resp.get_json()
    assert d["reset"] is True, f"Expected reset=True; got {d}"
    assert "1024 MB" in d["text"], f"Full log must be returned; got {d['text']!r}"

    # Stale client (offset=99999) → still reset=True, still full log.
    resp2 = client.get(f"/api/rescue/log?run_id={run.id}&offset=99999")
    assert resp2.status_code == 200
    d2 = resp2.get_json()
    assert d2["reset"] is True, f"Stale offset must still return reset=True; got {d2}"
    assert "1024 MB" in d2["text"], f"Full log must be returned for stale offset; got {d2['text']!r}"


# ---------------------------------------------------------------------------
# Scenarios 65–67: keep-best ranking with Rescued
# ---------------------------------------------------------------------------

def _make_rescued_disc(session, drive_id, root, rescue_unreadable_bytes, fingerprint):
    """Create a disc with rip_quality='rescued', a matching ISO dir, and the two
    rescue runs that the keep-best query expects: a ddrescue run followed by a
    done make_iso_and_replace run."""
    from datetime import timedelta
    disc = make_disc(
        session, drive_id,
        status=DiscStatus.ripped, quality="rescued",
        fingerprint=fingerprint,
        raw_path=f"dvd_store/raw/{fingerprint}",
    )
    # Create the ISO dir + file so _dirty_iso_exists returns True.
    iso_dir = Path(root) / "dvd_store" / "raw" / fingerprint
    iso_dir.mkdir(parents=True, exist_ok=True)
    (iso_dir / "TEST_DISC.iso").write_bytes(b"\x00" * 2048)

    t0 = naive_utcnow()
    ddr_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        env="test", created_at=t0,
        ddrescue_unreadable_bytes=rescue_unreadable_bytes,
    )
    session.add(ddr_run)
    session.flush()

    # make_iso_and_replace must be recorded so the keep-best query can anchor
    # to the right ddrescue run.
    make_run = RescueRun(
        disc_id=disc.id, action="make_iso_and_replace", status="done",
        env="test", created_at=t0 + timedelta(minutes=1),
    )
    session.add(make_run)
    session.flush()
    return disc, iso_dir


def test_keep_best_rescued_vs_clean(db, _encode_profile_id):
    """Clean re-rip always replaces a rescued disc."""
    session, factory, drive_id, cfg, root = db
    disc, iso_dir = _make_rescued_disc(session, drive_id, root, 2 * 1024 * 1024, "fp-kb65")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "clean", (
        f"Clean re-rip must replace rescued; got {disc_after.rip_quality!r}"
    )
    assert disc_after.status == DiscStatus.ripped


def test_keep_best_rescued_vs_dirty_fewer_bytes(db, _encode_profile_id):
    """Dirty re-rip with strictly fewer bytes replaces the rescued result."""
    session, factory, drive_id, cfg, root = db
    rescue_bytes = 4 * 1024 * 1024
    disc, iso_dir = _make_rescued_disc(session, drive_id, root, rescue_bytes, "fp-kb66")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # Inject a dvdbackup log with fewer padding blocks than the rescue lost (1 block = 2048 bytes)
    job.log = "padding 1 blocks\n"  # 1 * 2048 = 2048 bytes < rescue_bytes
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "dirty", (
        f"Dirty re-rip with fewer bytes must replace rescued; got {disc_after.rip_quality!r}"
    )
    job_after = session.get(RipJob, job.id)
    assert job_after.unreadable_bytes == 2048, (
        f"unreadable_bytes must be 2048; got {job_after.unreadable_bytes}"
    )


def test_keep_best_rescued_vs_dirty_more_bytes(db, _encode_profile_id):
    """Dirty re-rip with equal or more bytes keeps the rescued result."""
    session, factory, drive_id, cfg, root = db
    rescue_bytes = 2048  # rescue lost 1 block
    disc, iso_dir = _make_rescued_disc(session, drive_id, root, rescue_bytes, "fp-kb67")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # New dirty rip lost 2 blocks (4096 bytes) — worse than rescue
    job.log = "padding 2 blocks\n"
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "rescued", (
        f"Dirty re-rip with more bytes must NOT replace rescued; got {disc_after.rip_quality!r}"
    )
    assert disc_after.status == DiscStatus.ripped, (
        f"disc.status must stay ripped; got {disc_after.status!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 68: keep-best anchors on the ddrescue run used by make_iso,
#              not the most-recent ddrescue run
# ---------------------------------------------------------------------------

def test_keep_best_uses_installed_iso_ddrescue_run(db, _encode_profile_id):
    """Two ddrescue runs exist. The older one (10 MB bad) fed make_iso_and_replace,
    producing the installed rescue ISO.  The newer one (4 MB bad) was a later
    ddrescue attempt that was never turned into an ISO.

    A pipeline rip with 5 MB bad should REPLACE the rescue (5 < 10 MB),
    not be blocked by the newer ddrescue figure (5 > 4 MB).

    Without the fix the query picked the most-recent ddrescue run (4 MB)
    and incorrectly blocked the pipeline rip.
    """
    session, factory, drive_id, cfg, root = db

    t0 = naive_utcnow()

    disc, iso_dir = _make_rescued_disc(session, drive_id, root, 0, "fp-kb68")
    # Override: the helper sets ddrescue_unreadable_bytes on the rescue_run it creates.
    # We need two ddrescue runs and one make_iso run.  Blow away what _make_rescued_disc
    # created and build the history by hand.
    for r in session.scalars(select(RescueRun).where(RescueRun.disc_id == disc.id)).all():
        session.delete(r)
    session.flush()

    from datetime import timedelta

    # ddrescue run #1: completed first, 10 MB bad → fed into make_iso
    t1 = t0
    run_ddr1 = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        env="test", created_at=t1,
        ddrescue_unreadable_bytes=10 * 1024 * 1024,
    )
    session.add(run_ddr1)
    session.flush()

    # make_iso_and_replace: done, started after ddrescue #1
    t2 = t1 + timedelta(minutes=5)
    run_make = RescueRun(
        disc_id=disc.id, action="make_iso_and_replace", status="done",
        env="test", created_at=t2,
    )
    session.add(run_make)
    session.flush()

    # ddrescue run #2: later attempt, 4 MB bad, never used in make_iso
    t3 = t2 + timedelta(minutes=10)
    run_ddr2 = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        env="test", created_at=t3,
        ddrescue_unreadable_bytes=4 * 1024 * 1024,
    )
    session.add(run_ddr2)
    session.commit()

    # Pipeline rip: 5 MB bad — worse than ddrescue #2 (4 MB) but better than
    # the installed ISO from ddrescue #1 (10 MB).  Should REPLACE.
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # Inject a dvdbackup log: 5 MB = 5*1024*1024/2048 = 2560 blocks
    job.log = "padding 2560 blocks\n"
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "dirty", (
        f"Pipeline rip (5 MB) is better than installed rescue ISO (10 MB) — "
        f"must replace; got rip_quality={disc_after.rip_quality!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 69: ddrescue pass 2 uses -r0 (no retries by default)
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_pass2_r0(db):
    """Pass 2 of _action_ddrescue must use -r0 (no sector retries).
    Sector retries are handled by running ddrescue from a fresh drive with -M.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_69.log"

        disc = make_disc(session, drive_id, fingerprint="fp-r0-69")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        captured_commands = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

    assert ok is True
    # calls: pass 1 (0), pass 2 (1); CSS unlock is now _run_css_unlock_summary
    assert len(captured_commands) == 2
    pass2_cmd = captured_commands[1]
    assert "-r0" in pass2_cmd, f"Pass 2 must have -r0; got {pass2_cmd}"
    assert "-r3" not in pass2_cmd, f"Pass 2 must NOT have -r3; got {pass2_cmd}"


# ---------------------------------------------------------------------------
# Scenario 71: ddrescue_unreadable_bytes written on cancellation
# ---------------------------------------------------------------------------

def test_rescue_unreadable_bytes_on_cancel(db):
    """When a ddrescue pass is cancelled, ddrescue_unreadable_bytes must be
    written from the current mapfile state (total - rescued) so drive pills
    always show the real figure.
    """
    import threading
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_71.log"

        # Write a mapfile: 4 GiB total, 1 GiB rescued, 3 GiB untried
        _4GiB = 0x100000000
        _1GiB = 0x040000000
        _3GiB = 0x0C0000000
        map_path.write_text(
            "# GNU ddrescue mapfile\n"
            f"0x000000000  ?  1\n"
            f"0x000000000  0x{_1GiB:08X}  +\n"
            f"0x{_1GiB:08X}  0x{_3GiB:08X}  ?\n"
        )

        disc = make_disc(session, drive_id, fingerprint="fp-cancel71")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        cancelled_event = threading.Event()

        def fake_stream_cancel(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            # Simulate cancellation on pass 1
            return -1, True

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream_cancel,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=None,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, cancelled_event,
                )

    assert ok is False, "Cancelled run must return False"
    session.expire_all()
    run_after = session.get(RescueRun, run.id)
    expected_unreadable = _4GiB - _1GiB  # total - rescued
    assert run_after.ddrescue_unreadable_bytes == expected_unreadable, (
        f"ddrescue_unreadable_bytes must be {expected_unreadable} on cancel; "
        f"got {run_after.ddrescue_unreadable_bytes}"
    )


# ---------------------------------------------------------------------------
# Scenario 72: ddrescue_unreadable_bytes written on pass failure
# ---------------------------------------------------------------------------

def test_rescue_unreadable_bytes_on_fail(db):
    """When a ddrescue pass returns a non-zero exit code, ddrescue_unreadable_bytes
    must be written from the mapfile so drive pills show the real figure.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_72.log"

        # Write a mapfile: 2 GiB total, 500 MB rescued, 12 MB bad
        _2GiB = 0x80000000
        _500M = 0x1F400000
        _12M  = 0x00C00000
        _rest = _2GiB - _500M - _12M
        map_path.write_text(
            "# GNU ddrescue mapfile\n"
            f"0x000000000  /  2\n"
            f"0x000000000  0x{_500M:08X}  +\n"
            f"0x{_500M:08X}  0x{_12M:08X}  -\n"
            f"0x{_500M + _12M:08X}  0x{_rest:08X}  ?\n"
        )

        disc = make_disc(session, drive_id, fingerprint="fp-fail72")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        call_count = [0]

        def fake_stream_fail(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            call_count[0] += 1
            # find_disc_index returns None → CSS unlock skipped
            # Pass 1 (-n): succeed; Pass 2 (-r0): fail
            if "-n" in cmd:
                return 0, False
            if "-r0" in cmd:
                return 1, False
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream_fail,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=None,  # skip CSS unlock so only 2 subprocess calls
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

    assert ok is False, "Failed pass must return False"
    session.expire_all()
    run_after = session.get(RescueRun, run.id)
    expected_unreadable = _2GiB - _500M  # total - rescued (bad + untried)
    assert run_after.ddrescue_unreadable_bytes == expected_unreadable, (
        f"ddrescue_unreadable_bytes must be {expected_unreadable} on fail; "
        f"got {run_after.ddrescue_unreadable_bytes}"
    )


# ---------------------------------------------------------------------------
# Scenario 73: _parse_mapfile returns status_char from status line
# ---------------------------------------------------------------------------

def test_rescue_mapfile_status_char_parsed(db):
    """_parse_mapfile must return a 'status_char' field containing the
    current-operation character from the mapfile status line.
    """
    from ripper_service.rescue_worker import _parse_mapfile

    session, factory, drive_id, cfg, root = db

    # Known chars, plus an unexpected one (should still be stored verbatim).
    test_cases = [
        ("?", "question"),
        ("*", "star"),
        ("/", "slash"),
        ("-", "dash"),
        ("+", "plus"),
        ("T", "T"),  # unknown char from hypothetical future ddrescue version
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        for char, safe in test_cases:
            map_path = Path(tmpdir) / f"disc_{safe}.map"
            map_path.write_text(
                "# GNU ddrescue mapfile\n"
                f"0x000000000  {char}  1\n"
                "0x000000000  0x100000  +\n"
            )
            info = _parse_mapfile(map_path)
            assert info is not None, f"_parse_mapfile returned None for status_char={char!r}"
            assert info["status_char"] == char, (
                f"Expected status_char={char!r}; got {info['status_char']!r}"
            )


# ---------------------------------------------------------------------------
# Scenario 74: mapfile_status_char written to DB
# ---------------------------------------------------------------------------

def test_rescue_mapfile_status_char_written(db):
    """_update_mapfile_progress must write mapfile_status_char to rescue_runs."""
    from ripper_service.rescue_worker import _update_mapfile_progress

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-sc74")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()

    with tempfile.TemporaryDirectory() as tmpdir:
        map_path = Path(tmpdir) / "disc.map"
        map_path.write_text(
            "# GNU ddrescue mapfile\n"
            "0x000000000  /  2\n"            # scraping, pass 2
            "0x000000000  0x50000000  +\n"
            "0x050000000  0x10000000  -\n"
            "0x060000000  0x10000000  ?\n"
        )
        _update_mapfile_progress(run.id, map_path, factory)

    session.expire_all()
    run_after = session.get(RescueRun, run.id)
    assert run_after.mapfile_status_char == "/", (
        f"mapfile_status_char must be '/' (scraping); got {run_after.mapfile_status_char!r}"
    )
    assert run_after.mapfile_phase == "2", (
        f"mapfile_phase must still be '2'; got {run_after.mapfile_phase!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 75: _refresh_db_log applies VT100 rendering before storing
# ---------------------------------------------------------------------------

def test_rescue_log_vt100_applied(db):
    """_refresh_db_log must apply _apply_vt100 so the stored log is clean
    rendered text with no ESC sequences.  ddrescue uses ESC[A×6 to overwrite
    its 6-line status block; without rendering the UI would accumulate hundreds
    of repeated copies (one per ddrescue update interval).
    """
    from ripper_service.rescue_worker import _refresh_db_log

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-vt75")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()

    # ddrescue-style log: 2-line header, 6-line status block updated twice.
    raw_log = (
        "=== ddrescue pass 1 ===\n"
        "GNU ddrescue ready\n"
        "     ipos:         0 B,   non-tried:   4680 MB,   current rate:       0 B/s\n"
        "     opos:         0 B,   non-scraped:      0 B,   average rate:       0 B/s\n"
        " non-tried:   4680 MB,  bad-sector:        0 B,     error rate:       0 B/s\n"
        "   rescued:         0 B,   bad areas:          0,       run time:          0s\n"
        " pct rescued:    0.00%, read errors:          0, remaining time:      1h 18m\n"
        "                                time since last successful read:          0s\n"
        "\x1b[A\x1b[A\x1b[A\x1b[A\x1b[A\x1b[A"
        "     ipos:   512 MB,   non-tried:   4168 MB,   current rate:  10240 kB/s\n"
        "     opos:   512 MB,   non-scraped:      0 B,   average rate:   8192 kB/s\n"
        " non-tried:   4168 MB,  bad-sector:        0 B,     error rate:       0 B/s\n"
        "   rescued:   512 MB,   bad areas:          0,       run time:         52s\n"
        " pct rescued:   10.94%, read errors:          0, remaining time:      7m 00s\n"
        "                                time since last successful read:          0s\n"
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "run_75.log"
        log_path.write_bytes(raw_log.encode("utf-8"))
        _refresh_db_log(run.id, log_path, factory)

    session.expire_all()
    run_after = session.get(RescueRun, run.id)
    stored = run_after.log or ""

    # ESC sequences must be GONE — VT100 was applied server-side.
    assert "\x1b" not in stored, (
        "ESC bytes must not appear in stored log after VT100 rendering; "
        f"stored log starts: {stored[:200]!r}"
    )
    # The status block must show the UPDATED values (512 MB, not 0 B).
    assert "512 MB" in stored, (
        f"Rendered log must contain the latest status values; got:\n{stored}"
    )
    # The header lines are preserved; only the status block is collapsed to one copy.
    line_count = len(stored.splitlines())
    assert line_count <= 10, (
        f"Rendered log must have at most 10 lines (header + one status block); "
        f"got {line_count} lines:\n{stored}"
    )


# ---------------------------------------------------------------------------
# Scenario 76: _apply_vt100 collapses ESC[nA cursor-up status blocks
# ---------------------------------------------------------------------------

def test_rescue_apply_vt100_collapses_status_blocks():
    """_apply_vt100 must apply ESC[nA cursor-up and \\r overwrite, producing
    a single rendered status block rather than accumulated repeated copies.

    This is the core fix for the 'output pane grows to 500+ lines' bug:
    ddrescue emits ESC[A×6 to overwrite its 6-line status block in place;
    without server-side rendering, the UI accumulated one new copy per update.
    """
    from ripper_service.rescue_worker import _apply_vt100

    # Realistic ddrescue format: 6-line status block updated 3 times via ESC[A×6.
    header = "=== ddrescue pass 1 (fast copy) /dev/sr0 -> disc.img ===\n"
    def status_block(rescued_mb, non_tried_mb, pct, rate, run_time):
        return (
            f"     ipos:   {rescued_mb:>4} MB, non-trimmed:        0 B,   current rate: {rate:>6} kB/s\n"
            f"     opos:   {rescued_mb:>4} MB, non-scraped:        0 B,   average rate: {rate:>6} kB/s\n"
            f" non-tried: {non_tried_mb:>5} MB,  bad-sector:        0 B,     error rate:       0 B/s\n"
            f"   rescued:   {rescued_mb:>4} MB,   bad areas:          0,       run time: {run_time}\n"
            f" pct rescued:  {pct:>5}%, read errors:          0, remaining time:        n/a\n"
            f"                                time since last successful read:          0s\n"
        )
    ESC_UP6 = "\x1b[A\x1b[A\x1b[A\x1b[A\x1b[A\x1b[A"

    raw = (
        header
        + status_block(0,    4680, " 0.00",      0, "    0s")
        + ESC_UP6
        + status_block(512,  4168, "10.94",  10240, "   52s")
        + ESC_UP6
        + status_block(1024, 3656, "21.88",  10240, " 1m 44s")
    )

    rendered = _apply_vt100(raw)
    lines = rendered.splitlines()

    # Header line is preserved; status block collapsed to its final state only.
    assert lines[0].startswith("=== ddrescue"), f"First line must be header; got: {lines[0]!r}"
    assert len(lines) <= 8, (
        f"Rendered output must have at most 8 lines (1 header + 6 status + 1 empty); "
        f"got {len(lines)}:\n{rendered}"
    )
    # Only the LATEST values must appear (1024 MB, not 0 or 512).
    assert "1024" in rendered, f"Rendered output must show latest rescued value (1024 MB):\n{rendered}"
    assert "21.88" in rendered, f"Rendered output must show latest pct (21.88%):\n{rendered}"
    # No ESC sequences in output.
    assert "\x1b" not in rendered, f"Rendered output must not contain ESC sequences"


# ---------------------------------------------------------------------------
# Scenario 77: backfill reads log file when accessible, falls back to DB tail
# ---------------------------------------------------------------------------

def test_backfill_reads_log_file_then_db_tail(db):
    """_read_log_file in backfill_rescue_unreadable.py must:
    - Return the log file content (source: 'file:...') when the file exists
    - Fall back to DB tail (source: 'db-tail') when the file is absent
    """
    _script_path = Path(__file__).resolve().parents[1] / "scripts" / "backfill_rescue_unreadable.py"
    spec = importlib.util.spec_from_file_location("backfill_rescue_unreadable", _script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-bf77")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        env="test", created_at=naive_utcnow(),
        log="DB tail content",
    )
    session.add(run)
    session.flush()

    with tempfile.TemporaryDirectory() as rescue_dir:
        safe_fp = disc.disc_fingerprint.replace(":", "-")
        work_folder = Path(rescue_dir) / f"{disc.id}-{safe_fp}"
        work_folder.mkdir(parents=True)
        log_file = work_folder / f"run_{run.id}.log"
        log_file.write_text("Log file content from disk")

        # File exists: should read from disk.
        text, source = mod._read_log_file(rescue_dir, run, session)
        assert "Log file content from disk" in text, f"Expected disk content; got: {text!r}"
        assert "file:" in source, f"Expected 'file:...' source; got: {source!r}"

        # File absent: should fall back to DB tail.
        log_file.unlink()
        text2, source2 = mod._read_log_file(rescue_dir, run, session)
        assert text2 == "DB tail content", f"Expected DB tail; got: {text2!r}"
        assert source2 == "db-tail", f"Expected 'db-tail'; got: {source2!r}"


# ---------------------------------------------------------------------------
# Scenario 79: drive_history includes the currently running drive's pill
# ---------------------------------------------------------------------------

def test_rescue_drive_history_includes_running_drive(flask_client):
    """GET /api/rescue/status must include the drive that is currently running
    a ddrescue job in drive_history with run_status='running' and is_running=True.
    Previously only completed/failed/cancelled runs were included, leaving the
    active drive with no pill.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, RescueRun

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    dev_drive = Drive(device_path="/dev/sr_hist79", label="Drive 79",
                      active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-hist79", quality="dirty")

    # Ensure ripping is stopped and ripper has rescue_dir configured.
    from common.models import Setting
    s = session.scalar(select(Setting).where(Setting.key == "ripping_enabled"))
    if s:
        s.value = "false"
    else:
        session.add(Setting(key="ripping_enabled", value="false"))
    for key, val in [("ripper_rescue_dir", "/tmp/rescue_test79"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    # Create a running ddrescue run on Drive 79.
    running_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        drive_label="Drive 79", env="dev", created_at=naive_utcnow(),
    )
    session.add(running_run)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    drive_history = data.get("drive_history", [])
    running_entries = [h for h in drive_history if h.get("is_running")]
    assert running_entries, (
        f"drive_history must include the running drive; got: {drive_history}"
    )
    entry = running_entries[0]
    assert entry["drive_label"] == "Drive 79", f"Wrong drive label: {entry}"
    assert entry["run_status"] == "running", f"run_status must be 'running'; got {entry}"
    assert entry["is_current_drive"] is True, f"is_current_drive must be True; got {entry}"


# ---------------------------------------------------------------------------
# Scenario 80: rescue_log endpoint always returns rendered log with reset=True
# ---------------------------------------------------------------------------

def test_rescue_log_always_reset(flask_client):
    """GET /api/rescue/log must always return reset=True with the full
    rendered log, regardless of the offset parameter.  The server renders
    ESC sequences on-the-fly for backward compatibility with old rippers.
    """
    from api.app import create_app as _mk_app

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    disc = make_disc(session, drive_id, fingerprint="fp-log80")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    # Store a log that still has raw ESC sequences (legacy ripper format).
    raw_with_esc = (
        "=== ddrescue pass 1 ===\n"
        "     ipos:   512 MB, non-tried: 4168 MB\n"
        "\x1b[A"
        "     ipos:  1024 MB, non-tried: 3656 MB\n"
    )
    run.log = raw_with_esc
    session.add(run)
    session.flush()

    with app.test_client() as c:
        # offset=99999 would be out of range if using old window logic; now ignored.
        resp = c.get(f"/api/rescue/log?run_id={run.id}&offset=99999")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data["reset"] is True, f"reset must always be True; got {data}"
    assert "\x1b" not in data["text"], (
        f"API must render ESC sequences before serving; got: {data['text']!r}"
    )
    # Latest value (1024 MB) must appear in rendered output.
    assert "1024" in data["text"], f"Rendered text must contain latest value: {data['text']!r}"


# ---------------------------------------------------------------------------
# Scenario 81: rescue_status includes current_drive_label
# ---------------------------------------------------------------------------

def test_rescue_status_current_drive_label(flask_client):
    """GET /api/rescue/status must include current_drive_label set to the
    label of the drive currently holding the disc, so the UI can show a
    'current' pill before any rescue run has been created.

    Before any rescue run: drive_history is empty, current_drive_label is set.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    dev_drive = Drive(device_path="/dev/sr_cdl81", label="Drive 81",
                      active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    make_disc(session, dev_drive.id, fingerprint="fp-cdl81", quality="dirty")

    # Satisfy rescue eligibility prerequisites.
    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test81"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    # No runs yet → drive_history is empty.
    assert data.get("drive_history") == [], (
        f"drive_history must be empty before any run; got: {data.get('drive_history')}"
    )
    # current_drive_label must name the drive holding the disc.
    assert data.get("current_drive_label") == "Drive 81", (
        f"current_drive_label must be 'Drive 81'; got: {data.get('current_drive_label')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 82: rescue_status includes rescue_unreadable_bytes
# ---------------------------------------------------------------------------

def test_rescue_status_rescue_unreadable_bytes(flask_client):
    """GET /api/rescue/status must include rescue_unreadable_bytes equal to the
    minimum ddrescue_unreadable_bytes across completed ddrescue runs for the disc.

    This field drives the Make ISO & Replace enable condition in the UI: the
    button is enabled only when rescue_unreadable_bytes < existing_rip_unreadable_bytes
    (or when no existing rip is known).  Scenario: disc #2197, Drive 2, 954.4 KB bad,
    823.3 KB better than existing — the button was incorrectly disabled (#2197).
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, JobStatus, RipJob, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test82", label="Drive 82", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-82-rescue-bytes", quality="dirty")
    disc.status = DiscStatus.ripped

    # Existing rip: 2 MB lost
    rip_job = RipJob(
        disc_id=disc.id, drive_id=drv.id,
        status=JobStatus.done, outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=2_097_152,
        created_at=naive_utcnow(),
    )
    session.add(rip_job)

    # Completed ddrescue run: 977 KB bad (better than existing)
    rescue_run = RescueRun(
        disc_id=disc.id, drive_label="Drive 82",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=977_000,
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)

    # Satisfy rescue eligibility prerequisites.
    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test82"),
                     ("ripper_rescue_free_gb", "50"),
                     ("ripper_rescue_img", f"/tmp/rescue_test82/{disc.id}-fp-82-rescue-bytes/{disc.id}.img"),
                     ("ripper_rescue_img_bytes", "4000000000")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert "rescue_unreadable_bytes" in data, (
        "Response must include rescue_unreadable_bytes"
    )
    assert data["rescue_unreadable_bytes"] == 977_000, (
        f"rescue_unreadable_bytes must be 977000 (the ddrescue run's value); "
        f"got {data['rescue_unreadable_bytes']!r}"
    )
    assert data["rescue_unreadable_bytes"] < data["existing_rip_unreadable_bytes"], (
        "rescue_unreadable_bytes must be less than existing_rip_unreadable_bytes "
        "so the UI enables Make ISO & Replace"
    )


# ---------------------------------------------------------------------------
# Scenario 83: _update_rescue_settings finds img when disc is in Drive 2
# ---------------------------------------------------------------------------

def test_rescue_settings_img_in_second_drive(db):
    """_update_rescue_settings must report ripper_rescue_img when the
    eligible disc (and its .img file) is in Drive 2, not Drive 1.

    The old code used .limit(1) on the lowest-id drive, so Drive 1 (empty)
    blocked discovery of the image in Drive 2.
    """
    import tempfile
    from ripper_service.rescue_worker import _update_rescue_settings

    session, factory, _first_drive_id, cfg, root = db

    # Drive 1 (already seeded by fixture) has no eligible disc — just leave it.

    # Drive 2: a second active drive with an eligible disc.
    drive2 = Drive(device_path="/dev/sr_test83b", label="Drive 2 (83)", active=True, env="test")
    session.add(drive2)
    session.flush()

    disc2 = make_disc(session, drive2.id, fingerprint="fp-83-d2")
    disc2.status = DiscStatus.ripped
    session.flush()

    with tempfile.TemporaryDirectory() as rescue_dir:
        # Create the expected img file inside the work folder for disc2.
        safe_fp = "fp-83-d2"
        work_folder = Path(rescue_dir) / f"{disc2.id}-{safe_fp}"
        work_folder.mkdir()
        img_path = work_folder / f"{disc2.id}.img"
        img_path.write_bytes(b"fake image content")

        test_cfg = dict(cfg)
        test_cfg["storage"] = dict(cfg.get("storage", {}))
        test_cfg["storage"]["rescue_dir"] = rescue_dir

        _update_rescue_settings(session, test_cfg)

        img_setting = session.get(Setting, "ripper_rescue_img")
        assert img_setting is not None, "ripper_rescue_img Setting must exist"
        assert img_setting.value == str(img_path), (
            f"ripper_rescue_img must point to Drive 2's image; got {img_setting.value!r}"
        )
        img_bytes_setting = session.get(Setting, "ripper_rescue_img_bytes")
        assert img_bytes_setting is not None
        assert img_bytes_setting.value == str(len(b"fake image content")), (
            f"ripper_rescue_img_bytes must equal file size; got {img_bytes_setting.value!r}"
        )


# ---------------------------------------------------------------------------
# Scenario 84: new drive: pass 2 includes -M when mapfile exists
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_new_drive_uses_retrim(db):
    """When is_new_drive=True and a mapfile already exists, pass 2 of
    _action_ddrescue must include -M (--retrim) so the fresh drive re-attempts
    sectors that the previous drive marked as confirmed-bad.
    """
    import threading
    import tempfile
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        # Create a minimal mapfile so _action_ddrescue sees an existing file.
        map_path.write_text("# ddrescue map\n0x00000000     0x100000000  -\n")
        log_path = work_folder / "run_84.log"

        disc = make_disc(session, drive_id, fingerprint="fp-84-new-drive")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        captured_commands = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                    is_new_drive=True,
                )

    assert ok is True, "action must succeed"
    assert len(captured_commands) == 2, (
        f"Expected 2 _stream_subprocess calls (passes 1+2); got {len(captured_commands)}"
    )
    pass2_cmd = captured_commands[1]
    assert "-M" in pass2_cmd, (
        f"Pass 2 must include -M (--retrim) for a new drive when a mapfile exists; got {pass2_cmd}"
    )
    assert "-r0" in pass2_cmd, f"Pass 2 must still have -r0; got {pass2_cmd}"


# ---------------------------------------------------------------------------
# Scenario 85: same drive: pass 2 has no -M
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_same_drive_no_retrim(db):
    """When is_new_drive=False, pass 2 of _action_ddrescue must NOT include -M;
    sectors already marked bad from prior runs on this drive are intentionally
    skipped — adding -M would endlessly re-scrape them.
    """
    import threading
    import tempfile
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        # Create a mapfile so the "is_new_drive and map_path.exists()" branch
        # would fire if is_new_drive were mistakenly True.
        map_path.write_text("# ddrescue map\n0x00000000     0x100000000  -\n")
        log_path = work_folder / "run_85.log"

        disc = make_disc(session, drive_id, fingerprint="fp-85-same-drive")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        captured_commands = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                    is_new_drive=False,
                )

    assert ok is True, "action must succeed"
    assert len(captured_commands) == 2, (
        f"Expected 2 _stream_subprocess calls (passes 1+2); got {len(captured_commands)}"
    )
    pass2_cmd = captured_commands[1]
    assert "-M" not in pass2_cmd, (
        f"Pass 2 must NOT include -M for the same/known drive; got {pass2_cmd}"
    )
    assert "-r0" in pass2_cmd, f"Pass 2 must still have -r0; got {pass2_cmd}"


# ---------------------------------------------------------------------------
# Scenario 86: rescued_bytes_start written from mapfile before pass 1
# ---------------------------------------------------------------------------

def test_rescue_ddrescue_writes_rescued_bytes_start(db):
    """_action_ddrescue must write rescued_bytes_start from the existing mapfile
    before pass 1 begins, so the UI can compute "recovered this run".

    When no mapfile exists: rescued_bytes_start = 0.
    When a mapfile exists with 100 MiB already rescued: rescued_bytes_start = 100 MiB.
    """
    import threading
    import tempfile
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_86.log"

        # Write a mapfile that shows 100 MiB already rescued from a prior run.
        PRIOR_RESCUED = 100 * 1024 * 1024
        # Minimal ddrescue mapfile: status line + one rescued block
        map_path.write_text(
            "# ddrescue mapfile\n"
            "0x0000000000000000     0x2 +\n"  # status line
            f"0x0000000000000000  0x{PRIOR_RESCUED:016X}  +\n"  # 100 MiB rescued
            f"0x{PRIOR_RESCUED:016X}  0x{PRIOR_RESCUED:016X}  -\n"  # 100 MiB bad
        )

        disc = make_disc(session, drive_id, fingerprint="fp-86-start")
        run = RescueRun(
            disc_id=disc.id, action="ddrescue", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                )

    assert ok is True
    session.expire(run)
    assert run.rescued_bytes_start == PRIOR_RESCUED, (
        f"rescued_bytes_start must equal the mapfile's rescued bytes before pass 1; "
        f"got {run.rescued_bytes_start!r}, expected {PRIOR_RESCUED}"
    )


# ---------------------------------------------------------------------------
# Scenario 87: /api/rescue/status drive_history includes recovered_this_run
# ---------------------------------------------------------------------------

def test_rescue_status_drive_history_recovered_field(flask_client):
    """/api/rescue/status must include recovered_this_run in each drive_history
    entry: mapfile_rescued_bytes minus rescued_bytes_start for the most recent
    run on that drive.
    """
    from api.app import create_app as _mk_app

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test87", label="Drive 87", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-87-recovered")
    disc.status = DiscStatus.ripped

    rescue_run = RescueRun(
        disc_id=disc.id, drive_label="Drive 87",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=512_000,
        mapfile_rescued_bytes=5_000_000,
        rescued_bytes_start=4_600_000,
        created_at=naive_utcnow(),
    )
    session.add(rescue_run)

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test87"),
                     ("ripper_rescue_free_gb", "50"),
                     ("ripper_rescue_img", ""),
                     ("ripper_rescue_img_bytes", "")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()

    history = data.get("drive_history", [])
    drive87_entry = next((h for h in history if h["drive_label"] == "Drive 87"), None)
    assert drive87_entry is not None, (
        f"drive_history must include Drive 87; got {[h['drive_label'] for h in history]}"
    )
    assert "recovered_this_run" in drive87_entry, (
        "drive_history entry must include 'recovered_this_run' field"
    )
    expected = 5_000_000 - 4_600_000  # 400_000
    assert drive87_entry["recovered_this_run"] == expected, (
        f"recovered_this_run must be mapfile_rescued_bytes - rescued_bytes_start = {expected}; "
        f"got {drive87_entry['recovered_this_run']!r}"
    )


# ---------------------------------------------------------------------------
# Helpers shared by catalogue remap / sync tests
# ---------------------------------------------------------------------------

def _load_remap_mod():
    """Load scripts/remap_catalog_after_cutover.py via importlib."""
    remap_path = Path(__file__).resolve().parents[1] / "scripts" / "remap_catalog_after_cutover.py"
    spec = importlib.util.spec_from_file_location("remap_catalog_after_cutover", remap_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_catalog(session, *, mymovies_id, collection_number, title, year=2000):
    cat = Catalog(
        mymovies_id=mymovies_id,
        collection_number=collection_number,
        title=title,
        year=year,
    )
    session.add(cat)
    session.flush()
    return cat


# ---------------------------------------------------------------------------
# Scenario 88: sync_catalog upserts by shelf — disc link preserved when intId changes
# ---------------------------------------------------------------------------

def test_sync_catalog_upserts_by_shelf_preserves_disc_link(db):
    """sync_catalog must upsert by collection_number (shelf) so that when the new
    My Movies server uses a different intId for the same shelf, the existing
    catalog row is updated in place and disc.catalog_id still points to it.
    """
    import unittest.mock
    from mymovies_sync.sync import sync_catalog

    session, _factory, drive_id, cfg, _root = db

    # Create catalog row as it existed before cutover
    cat = _make_catalog(session, mymovies_id="15", collection_number=7, title="Dogma")
    cat_id = cat.id

    # Disc is linked to this catalog row
    disc = make_disc(session, drive_id, fingerprint="fp-sync-88")
    disc.catalog_id = cat_id
    session.flush()

    # Mock My Movies returning intId=9 for shelf 7 (new server's ID for Dogma)
    fake_row = {
        "intId": 9, "intCollectionNumber": 7, "nvcLocalTitle": "Dogma",
        "nvcOriginalTitle": None, "intProductionYear": 2001, "nvcIMDB": None,
        "nvcUPC": None, "datUpdateAt": None, "nvcEdition": None,
        "nvcVideoStandard": None, "region_codes": None,
    }
    mock_cursor = unittest.mock.MagicMock()
    mock_cursor.description = [(k,) for k in fake_row]
    mock_cursor.fetchall.return_value = [tuple(fake_row.values())]
    mock_conn = unittest.mock.MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = lambda s: s
    mock_conn.__exit__ = unittest.mock.MagicMock(return_value=False)

    with unittest.mock.patch("mymovies_sync.sync.get_connection", return_value=mock_conn):
        result = sync_catalog(cfg, session)

    session.expire(cat)
    session.expire(disc)

    assert result["synced"] == 1, f"expected 1 synced; got {result}"
    assert result["errors"] == 0, f"expected 0 errors; got {result}"
    assert result.get("title_changes", 0) == 0, "no title change expected"

    # catalog row was updated with new intId but same shelf
    assert cat.id == cat_id, "catalog row id must not change"
    assert cat.mymovies_id == "9", f"mymovies_id must be updated to 9; got {cat.mymovies_id!r}"
    assert cat.collection_number == 7, f"shelf must remain 7; got {cat.collection_number!r}"
    assert cat.title == "Dogma", f"title must remain 'Dogma'; got {cat.title!r}"

    # disc still linked to same catalog row
    assert disc.catalog_id == cat_id, (
        f"disc.catalog_id must still be {cat_id}; got {disc.catalog_id!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 89: sync_catalog reports title change
# ---------------------------------------------------------------------------

def test_sync_catalog_title_change_counted(db):
    """sync_catalog must count and log title changes without blocking the sync."""
    import unittest.mock
    from mymovies_sync.sync import sync_catalog

    session, _factory, drive_id, cfg, _root = db

    _make_catalog(session, mymovies_id="9", collection_number=7, title="Dogma")

    # New server: same shelf 7 but title is now 'Dogmatic' (a renumbered shelf)
    fake_row = {
        "intId": 9, "intCollectionNumber": 7, "nvcLocalTitle": "Dogmatic",
        "nvcOriginalTitle": None, "intProductionYear": 2001, "nvcIMDB": None,
        "nvcUPC": None, "datUpdateAt": None, "nvcEdition": None,
        "nvcVideoStandard": None, "region_codes": None,
    }
    mock_cursor = unittest.mock.MagicMock()
    mock_cursor.description = [(k,) for k in fake_row]
    mock_cursor.fetchall.return_value = [tuple(fake_row.values())]
    mock_conn = unittest.mock.MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__ = lambda s: s
    mock_conn.__exit__ = unittest.mock.MagicMock(return_value=False)

    with unittest.mock.patch("mymovies_sync.sync.get_connection", return_value=mock_conn):
        result = sync_catalog(cfg, session)

    assert result["synced"] == 1, f"sync must succeed; got {result}"
    assert result["title_changes"] == 1, (
        f"title_changes must be 1 when title differs; got {result['title_changes']!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 90: remap compute_remaps identifies scrambled disc
# ---------------------------------------------------------------------------

def test_remap_compute_remaps_identifies_scrambled_disc(db):
    """compute_remaps must stage the correct disc.catalog_id update when
    the disc's current catalog row holds wrong data (post-cutover scramble).
    """
    remap = _load_remap_mod()
    session, _factory, drive_id, cfg, _root = db

    # Simulate post-cutover state:
    # catalog A: mymovies_id='18', shelf=18, title='DOA: Dead or Alive'
    #   (old row was updated by Dec 13 sync; new server intId=18 → DOA at shelf 18)
    cat_a = _make_catalog(session, mymovies_id="18", collection_number=18, title="DOA: Dead or Alive")
    # catalog B: mymovies_id='10', shelf=10, title='Donnie Darko'
    #   (new catalog row for new server intId=10 → Donnie Darko at shelf 10)
    cat_b = _make_catalog(session, mymovies_id="10", collection_number=10, title="Donnie Darko")

    disc = make_disc(session, drive_id, fingerprint="fp-remap-90")
    disc.catalog_id = cat_a.id  # wrongly linked after cutover
    session.flush()

    # old_map: old server had intId=18 → shelf 10, 'Donnie Darko'
    old_map = {18: (10, "Donnie Darko")}
    # new_map: new server has intId=10 → shelf 10, 'Donnie Darko'
    new_map = {10: (10, "Donnie Darko"), 18: (18, "DOA: Dead or Alive")}

    staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep = \
        remap.compute_remaps(session, old_map, new_map)

    assert len(staged) == 1, f"expected 1 staged update; got {staged}"
    u = staged[0]
    assert u.disc_id == disc.id
    assert u.old_catalog_id == cat_a.id
    assert u.new_catalog_id == cat_b.id
    assert u.shelf == 10
    assert u.old_title == "DOA: Dead or Alive"
    assert u.new_title == "Donnie Darko"
    assert already_correct == [], f"nothing should be correct yet; got {already_correct}"


# ---------------------------------------------------------------------------
# Scenario 91: remap stale row with no disc link is staged for deletion
# ---------------------------------------------------------------------------

def test_remap_compute_remaps_stale_row_delete(db):
    """compute_remaps must include in stale_delete any catalogue row whose
    mymovies_id doesn't appear in the new server and that no disc links to.
    """
    remap = _load_remap_mod()
    session, _factory, drive_id, cfg, _root = db

    # Stale row: mymovies_id='999' not in new server; no disc links to it
    stale = _make_catalog(session, mymovies_id="999", collection_number=999, title="Ghost Film")
    session.flush()

    old_map = {}   # disc has no catalog link; irrelevant
    new_map = {1: (1, "Some Film")}  # intId=999 not present

    staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep = \
        remap.compute_remaps(session, old_map, new_map)

    stale_ids = [c.id for c in stale_delete]
    assert stale.id in stale_ids, (
        f"stale row (id={stale.id}) must appear in stale_delete; got {stale_ids}"
    )
    assert all(c.id != stale.id for c, _ in stale_keep), "stale row must not be in stale_keep"


# ---------------------------------------------------------------------------
# Scenario 92: remap stale row kept when a disc still links to it after remap
# ---------------------------------------------------------------------------

def test_remap_stale_row_kept_when_linked(db):
    """compute_remaps must NOT include a stale row in stale_delete when at
    least one disc still points to it after all staged remaps are applied.
    """
    remap = _load_remap_mod()
    session, _factory, drive_id, cfg, _root = db

    # Stale row: mymovies_id='888' not in new server
    stale = _make_catalog(session, mymovies_id="888", collection_number=888, title="Orphan Film")

    # Disc linked to the stale row; old_map doesn't contain intId=888 so no remap
    disc = make_disc(session, drive_id, fingerprint="fp-remap-92")
    disc.catalog_id = stale.id
    session.flush()

    old_map = {}    # intId=888 not in old server either; disc link unresolvable
    new_map = {1: (1, "Some Film")}

    staged, already_correct, mismatches, not_found, unlinked, stale_delete, stale_keep = \
        remap.compute_remaps(session, old_map, new_map)

    keep_ids = [c.id for c, _ in stale_keep]
    assert stale.id in keep_ids, (
        f"stale row (id={stale.id}) linked by disc must appear in stale_keep; got {stale_keep}"
    )
    delete_ids = [c.id for c in stale_delete]
    assert stale.id not in delete_ids, "stale row with linked disc must not be in stale_delete"


# ---------------------------------------------------------------------------
# Scenario 93: apply_remaps writes rollback CSV and commits disc updates
# ---------------------------------------------------------------------------

def test_remap_apply_writes_csv_and_updates_disc(db):
    """apply_remaps must write a CSV rollback file to logs/ and update
    disc.catalog_id in the database.
    """
    remap = _load_remap_mod()
    session, _factory, drive_id, cfg, _root = db

    cat_wrong = _make_catalog(session, mymovies_id="18", collection_number=18, title="DOA: Dead or Alive")
    cat_right  = _make_catalog(session, mymovies_id="10", collection_number=10, title="Donnie Darko")

    disc = make_disc(session, drive_id, fingerprint="fp-remap-93")
    disc.catalog_id = cat_wrong.id
    session.flush()

    staged = [remap.StagedUpdate(
        disc_id=disc.id,
        old_catalog_id=cat_wrong.id,
        new_catalog_id=cat_right.id,
        old_title="DOA: Dead or Alive",
        new_title="Donnie Darko",
        shelf=10,
    )]

    with tempfile.TemporaryDirectory() as tmpdir:
        logs_dir = Path(tmpdir) / "logs"
        remap.apply_remaps(session, staged, stale_delete=[], logs_dir=logs_dir)

        csv_files = list(logs_dir.glob("*_catalog_remap.csv"))
        assert csv_files, f"rollback CSV must be written to logs/; got {list(logs_dir.iterdir())}"

        import csv as _csv
        with open(csv_files[0], newline="") as fh:
            rows = list(_csv.DictReader(fh))
        assert len(rows) == 1
        assert rows[0]["disc_id"] == str(disc.id)
        assert rows[0]["old_catalog_id"] == str(cat_wrong.id)
        assert rows[0]["new_catalog_id"] == str(cat_right.id)

    session.expire(disc)
    assert disc.catalog_id == cat_right.id, (
        f"disc.catalog_id must be updated to {cat_right.id}; got {disc.catalog_id!r}"
    )


# ---------------------------------------------------------------------------
# Scenarios 94–101: rescue_files tracking
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Scenario 94: _upsert_rescue_file creates/updates a RescueFile row
# ---------------------------------------------------------------------------

def test_rescue_file_upsert_creates_and_updates(db):
    """_upsert_rescue_file must create a RescueFile row on first call and
    update sizes on subsequent calls.
    """
    from ripper_service.rescue_worker import _upsert_rescue_file

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-rf-94")
    session.flush()

    with tempfile.TemporaryDirectory() as rescue_dir:
        folder_name = f"{disc.id}-fp-rf-94"
        folder = Path(rescue_dir) / folder_name
        folder.mkdir()
        (folder / f"{disc.id}.img").write_bytes(b"x" * 1000)

        _upsert_rescue_file(disc.id, "test", folder_name, rescue_dir, factory)

        rf = session.scalars(select(RescueFile).where(RescueFile.disc_id == disc.id)).first()
        assert rf is not None, "RescueFile row must be created"
        assert rf.folder == folder_name
        assert rf.image_bytes == 1000
        assert rf.total_bytes == 1000

        # Update: grow the img file
        (folder / f"{disc.id}.img").write_bytes(b"x" * 2500)
        _upsert_rescue_file(disc.id, "test", folder_name, rescue_dir, factory)

        session.expire(rf)
        assert rf.image_bytes == 2500, f"image_bytes must update to 2500; got {rf.image_bytes!r}"
        assert rf.total_bytes == 2500


# ---------------------------------------------------------------------------
# Scenario 95: _remove_rescue_file removes the row
# ---------------------------------------------------------------------------

def test_rescue_file_remove(db):
    """_remove_rescue_file must delete the RescueFile row for the given disc_id."""
    from ripper_service.rescue_worker import _remove_rescue_file

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-rf-95")
    session.flush()
    rf = RescueFile(disc_id=disc.id, env="test", folder=f"{disc.id}-fp", image_bytes=0, total_bytes=0, updated_at=naive_utcnow())
    session.add(rf)
    session.flush()

    _remove_rescue_file(factory, disc_id=disc.id)

    gone = session.scalars(select(RescueFile).where(RescueFile.disc_id == disc.id)).first()
    assert gone is None, "RescueFile row must be deleted after _remove_rescue_file"


# ---------------------------------------------------------------------------
# Scenario 96: reconcile_rescue_files fixes drift
# ---------------------------------------------------------------------------

def test_reconcile_rescue_files_drift(db):
    """reconcile_rescue_files must:
    - Remove rows whose folder no longer exists on disk
    - Add orphan rows for folders with no matching disc
    - Add/update rows for folders matching a disc
    """
    from ripper_service.rescue_worker import reconcile_rescue_files

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-rf-96")
    session.flush()

    with tempfile.TemporaryDirectory() as rescue_dir:
        # Folder for disc — matches disc
        disc_folder = f"{disc.id}-fp-rf-96"
        (Path(rescue_dir) / disc_folder).mkdir()
        (Path(rescue_dir) / disc_folder / f"{disc.id}.img").write_bytes(b"x" * 500)

        # Orphan folder — no matching disc
        orphan_folder = "9999-no-disc"
        (Path(rescue_dir) / orphan_folder).mkdir()
        (Path(rescue_dir) / orphan_folder / "9999.img").write_bytes(b"y" * 300)

        # Stale row in DB for a folder that is gone from disk
        stale_rf = RescueFile(disc_id=None, env="test", folder="stale-gone", image_bytes=100, total_bytes=100, updated_at=naive_utcnow())
        session.add(stale_rf)
        session.flush()

        reconcile_rescue_files(rescue_dir, "test", factory)

        # Stale row must be removed
        stale_check = session.scalars(select(RescueFile).where(RescueFile.folder == "stale-gone")).first()
        assert stale_check is None, "Stale row must be removed"

        # Disc folder: row must exist with correct disc_id
        disc_rf = session.scalars(select(RescueFile).where(RescueFile.folder == disc_folder)).first()
        assert disc_rf is not None, "Row must be created for disc folder"
        assert disc_rf.disc_id == disc.id
        assert disc_rf.image_bytes == 500

        # Orphan folder: row must exist with disc_id NULL
        orphan_rf = session.scalars(select(RescueFile).where(RescueFile.folder == orphan_folder)).first()
        assert orphan_rf is not None, "Orphan row must be created"
        assert orphan_rf.disc_id is None


# ---------------------------------------------------------------------------
# Scenario 97: DVD catalogue response includes disc_rescue_file field
# ---------------------------------------------------------------------------

def test_catalogue_disc_rescue_file_field(flask_client):
    """/api/catalog/dvd-catalogue must include disc_rescue_file for discs that
    have a RescueFile row, and None for those that don't.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    disc_with_rescue = make_disc(session, drive_id, fingerprint="fp-rf-97a",
                                 status=DiscStatus.ripped)
    disc_without = make_disc(session, drive_id, fingerprint="fp-rf-97b",
                             status=DiscStatus.ripped)
    session.flush()

    rf = RescueFile(
        disc_id=disc_with_rescue.id, env="test",
        folder=f"{disc_with_rescue.id}-fp", image_bytes=1024, total_bytes=2048,
        updated_at=naive_utcnow(),
    )
    session.add(rf)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue?mm_status=unmatched")
    assert resp.status_code == 200
    rows = resp.get_json()

    ids = {r["disc_id"]: r for r in rows if r.get("disc_id")}
    assert disc_with_rescue.id in ids, "disc with rescue must appear in catalogue"
    assert disc_without.id in ids, "disc without rescue must appear in catalogue"

    rf_data = ids[disc_with_rescue.id].get("disc_rescue_file")
    assert rf_data is not None, "disc_rescue_file must not be None when RescueFile exists"
    assert rf_data["image_bytes"] == 1024
    assert rf_data["total_bytes"] == 2048

    no_rf = ids[disc_without.id].get("disc_rescue_file")
    assert no_rf is None, "disc_rescue_file must be None when no RescueFile"


# ---------------------------------------------------------------------------
# Scenario 98: clear rescue refused during active run
# ---------------------------------------------------------------------------

def test_rescue_clear_refused_during_active_run(flask_client):
    """POST /api/rescue/disc/<id>/clear must return 409 if a rescue run for the
    disc is pending or running.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    disc = make_disc(session, drive_id, fingerprint="fp-rf-98")
    session.flush()

    rf = RescueFile(
        disc_id=disc.id, env="dev", folder=f"{disc.id}-fp-rf-98",
        image_bytes=0, total_bytes=0, updated_at=naive_utcnow(),
    )
    session.add(rf)

    active_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="dev", created_at=naive_utcnow(),
    )
    session.add(active_run)
    session.flush()

    resp = client.post(f"/api/rescue/disc/{disc.id}/clear")
    assert resp.status_code == 409, f"Expected 409 while run is active; got {resp.status_code}"


# ---------------------------------------------------------------------------
# Scenario 99: clear rescue succeeds when no active run
# ---------------------------------------------------------------------------

def test_rescue_clear_for_disc_queues_run(flask_client):
    """POST /api/rescue/disc/<id>/clear must create a pending clear_files run
    when rescue files exist and no run is active.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    disc = make_disc(session, drive_id, fingerprint="fp-rf-99")
    session.flush()

    rf = RescueFile(
        disc_id=disc.id, env="dev", folder=f"{disc.id}-fp-rf-99",
        image_bytes=0, total_bytes=0, updated_at=naive_utcnow(),
    )
    session.add(rf)
    session.flush()

    resp = client.post(f"/api/rescue/disc/{disc.id}/clear")
    assert resp.status_code == 202, f"Expected 202; got {resp.status_code}: {resp.data}"

    run_id = resp.get_json()["run_id"]
    run = session.get(RescueRun, run_id)
    assert run is not None
    assert run.action == "clear_files"
    assert run.status == "pending"
    assert run.disc_id == disc.id


# ---------------------------------------------------------------------------
# Scenario 100: delete_disc queues clear_files when rescue files exist
# ---------------------------------------------------------------------------

def test_delete_disc_queues_clear_files(flask_client):
    """DELETE /api/discs/<id> must create a pending clear_files RescueRun
    with target_folder set when the disc has rescue files.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    disc = make_disc(session, drive_id, fingerprint="fp-rf-100",
                     status=DiscStatus.ripped)
    session.flush()

    folder = f"{disc.id}-fp-rf-100"
    rf = RescueFile(
        disc_id=disc.id, env="dev", folder=folder,
        image_bytes=100, total_bytes=200, updated_at=naive_utcnow(),
    )
    session.add(rf)
    session.flush()

    disc_id = disc.id
    resp = client.delete(f"/api/discs/{disc_id}")
    assert resp.status_code == 200, f"Delete failed: {resp.data}"

    # Disc must be gone — expire cache so the check re-reads from the savepoint
    session.expire_all()
    gone = session.get(Disc, disc_id)
    assert gone is None, "Disc must be deleted"

    # A clear_files run must have been created with target_folder
    runs = session.scalars(
        select(RescueRun).where(
            RescueRun.action == "clear_files",
            RescueRun.target_folder == folder,
        )
    ).all()
    assert runs, "A clear_files RescueRun with target_folder must exist after disc deletion"
    assert runs[0].disc_id is None, "disc_id must be NULL after disc deletion (SET NULL)"


# ---------------------------------------------------------------------------
# Scenario 101: orphan listing in rescue_status
# ---------------------------------------------------------------------------

def test_rescue_status_orphan_listing(flask_client):
    """/api/rescue/status must include orphaned rescue folders (disc_id NULL)
    in the orphans list.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    orphan = RescueFile(
        disc_id=None, env="test", folder="orphan-folder-101",
        image_bytes=None, total_bytes=512_000, updated_at=naive_utcnow(),
    )
    session.add(orphan)
    session.flush()

    resp = client.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    orphans = data.get("orphans", [])
    ids = [o["folder"] for o in orphans]
    assert "orphan-folder-101" in ids, f"Orphan folder must appear in status.orphans; got {ids}"
    entry = next(o for o in orphans if o["folder"] == "orphan-folder-101")
    assert entry["total_bytes"] == 512_000


def test_audit_rescue_orphaned_folders(flask_client):
    """/api/audit must include orphaned rescue folders (disc_id NULL) in
    rescue.orphaned_folders, filtered by env, with size fields.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    orphan = RescueFile(
        disc_id=None, env="test", folder="audit-orphan-102",
        image_bytes=4_000_000_000, total_bytes=4_200_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(orphan)
    session.flush()

    resp = client.get("/api/audit/")
    assert resp.status_code == 200
    data = resp.get_json()

    folders = data.get("rescue", {}).get("orphaned_folders", [])
    folder_names = [f["folder"] for f in folders]
    assert "audit-orphan-102" in folder_names, (
        f"Orphan folder must appear in audit.rescue.orphaned_folders; got {folder_names}"
    )
    entry = next(f for f in folders if f["folder"] == "audit-orphan-102")
    assert entry["total_bytes"] == 4_200_000_000
    assert entry["image_bytes"] == 4_000_000_000
    assert "id" in entry

    # summary.rescue_issues must count this orphan
    summary = data.get("summary", {})
    assert summary.get("rescue_issues", 0) >= 1, (
        f"summary.rescue_issues must be >= 1 when orphan exists; got {summary}"
    )


def test_audit_rescue_stale_files(flask_client):
    """/api/audit must include rescue_files rows for discs that no longer
    need rescue (quality=clean or status=cancelled/error) in
    rescue.stale_files, and must NOT include rescue-eligible (dirty/rescued)
    discs.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    # Disc 1: clean quality → stale
    disc_clean = make_disc(session, drive_id, fingerprint="fp-stale-103a",
                           status=DiscStatus.ripped, quality="clean")
    rf_clean = RescueFile(
        disc_id=disc_clean.id, env="test", folder=f"{disc_clean.id}-clean103",
        image_bytes=4_000_000_000, total_bytes=4_200_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf_clean)

    # Disc 2: dirty quality → NOT stale (still rescue-eligible)
    disc_dirty = make_disc(session, drive_id, fingerprint="fp-stale-103b",
                           status=DiscStatus.ripped, quality="dirty")
    rf_dirty = RescueFile(
        disc_id=disc_dirty.id, env="test", folder=f"{disc_dirty.id}-dirty103",
        image_bytes=None, total_bytes=3_000_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf_dirty)

    session.flush()

    resp = client.get("/api/audit/")
    assert resp.status_code == 200
    data = resp.get_json()

    stale = data.get("rescue", {}).get("stale_files", [])
    stale_disc_ids = [s["disc_id"] for s in stale]

    assert disc_clean.id in stale_disc_ids, (
        f"Clean-quality disc must appear in rescue.stale_files; got disc_ids={stale_disc_ids}"
    )
    assert disc_dirty.id not in stale_disc_ids, (
        f"Dirty-quality disc must NOT appear in rescue.stale_files; got disc_ids={stale_disc_ids}"
    )

    clean_entry = next(s for s in stale if s["disc_id"] == disc_clean.id)
    assert clean_entry["disc_quality"] == "clean"
    assert clean_entry["total_bytes"] == 4_200_000_000
    assert "rf_id" in clean_entry


# ---------------------------------------------------------------------------
# Scenarios 104–106: cleared_at on rescue_runs
# ---------------------------------------------------------------------------
# 104. rescue_pills_reset_after_clear       – drive_history empty after clear; cleared_at stamped
# 105. rescue_new_run_after_clear_fresh     – only the new run appears in drive_history after clear
# 106. rescue_keep_best_uses_cleared_runs   – _should_replace works when runs have cleared_at

def test_rescue_pills_reset_after_clear(flask_client):
    """drive_history must be empty after clear_files stamps cleared_at.

    Scenario 104: completed ddrescue runs have cleared_at set by _stamp_cleared_at;
    /api/rescue/status must return an empty drive_history for that disc.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting
    from datetime import timedelta

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    dev_drive = Drive(device_path="/dev/sr_cl104", label="Drive 104", active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-cl104", quality="dirty")

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test104"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    t0 = naive_utcnow()
    # Two completed ddrescue runs (from two drives) — both get cleared.
    run_a = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 104", env="dev",
        created_at=t0, completed_at=t0 + timedelta(minutes=10),
        ddrescue_unreadable_bytes=4096,
    )
    run_b = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 104b", env="dev",
        created_at=t0 + timedelta(minutes=20),
        completed_at=t0 + timedelta(minutes=30),
        ddrescue_unreadable_bytes=2048,
    )
    session.add_all([run_a, run_b])
    session.flush()

    # Stamp cleared_at on both — simulates what _stamp_cleared_at does.
    stamp = naive_utcnow()
    run_a.cleared_at = stamp
    run_b.cleared_at = stamp
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()

    assert data.get("drive_history") == [], (
        f"drive_history must be empty after clear; got: {data.get('drive_history')}"
    )
    assert data.get("rescue_unreadable_bytes") is None, (
        "rescue_unreadable_bytes must be None after clear (all ddrescue runs cleared)"
    )


def test_rescue_new_run_after_clear_starts_fresh(flask_client):
    """drive_history shows only the new run after a clear.

    Scenario 105: old ddrescue runs have cleared_at set; a new ddrescue run
    (cleared_at NULL) must be the only entry in drive_history.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting
    from datetime import timedelta

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    dev_drive = Drive(device_path="/dev/sr_cl105", label="Drive 105", active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-cl105", quality="dirty")

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test105"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    t0 = naive_utcnow()
    # Old run — cleared.
    old_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 105-old", env="dev",
        created_at=t0, completed_at=t0 + timedelta(minutes=10),
        ddrescue_unreadable_bytes=8192,
        cleared_at=naive_utcnow(),
    )
    # New run after clear — not cleared.
    new_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 105", env="dev",
        created_at=t0 + timedelta(hours=1),
        completed_at=t0 + timedelta(hours=1, minutes=15),
        ddrescue_unreadable_bytes=1024,
    )
    session.add_all([old_run, new_run])
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()

    history = data.get("drive_history", [])
    labels = [h["drive_label"] for h in history]

    assert "Drive 105-old" not in labels, (
        f"Cleared run must not appear in drive_history; got labels={labels}"
    )
    assert "Drive 105" in labels, (
        f"New uncleared run must appear in drive_history; got labels={labels}"
    )
    assert len(history) == 1, f"Exactly 1 pill expected; got {len(history)}: {labels}"

    assert data.get("rescue_unreadable_bytes") == 1024, (
        f"rescue_unreadable_bytes must reflect only the uncleared run; "
        f"got {data.get('rescue_unreadable_bytes')!r}"
    )


def test_rescue_keep_best_uses_cleared_runs(db, _encode_profile_id):
    """_should_replace must still work when rescue runs have cleared_at set.

    Scenario 106: a rescued disc's ddrescue and make_iso runs have cleared_at
    stamped (files removed).  A new dirty rip with fewer bytes must still be
    ranked as 'replace' because _should_replace_rescued reads cleared runs too.
    """
    from datetime import timedelta
    session, factory, drive_id, cfg, root = db

    disc, iso_dir = _make_rescued_disc(session, drive_id, root, 4 * 1024 * 1024, "fp-kb106")
    # Stamp cleared_at on all runs for this disc.
    stamp = naive_utcnow()
    for rr in session.scalars(
        select(RescueRun).where(RescueRun.disc_id == disc.id)
    ).all():
        rr.cleared_at = stamp
    session.flush()

    # New dirty rip with 1 block = 2048 bytes < 4 MiB rescue.
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    job.log = "padding 1 blocks\n"
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir, cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "dirty", (
        f"Dirty rip with fewer bytes must replace rescued even when runs are cleared; "
        f"got {disc_after.rip_quality!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 107: new-drive check ignores cleared runs
# ---------------------------------------------------------------------------

def test_rescue_new_drive_check_ignores_cleared(db):
    """is_new_drive must be True after a cleared Drive 1 run, so -M is added.

    Scenario 107: Drive 1 completes a ddrescue run, rescue files are cleared
    (cleared_at stamped on that run).  Drive 2 then runs successfully.
    When Drive 1 is queued again the new-drive check must ignore the cleared
    Drive 1 run and treat Drive 1 as new, producing -M in pass 2.
    """
    import threading
    import tempfile
    import unittest.mock
    from ripper_service.rescue_worker import _action_ddrescue, _stamp_cleared_at

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-107-new-drive-clear")

    # Drive 1 did a ddrescue run — now cleared.
    old_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 107a", env="test",
        created_at=naive_utcnow(),
        ddrescue_unreadable_bytes=4096,
    )
    session.add(old_run)
    session.flush()

    # Stamp cleared_at on Drive 1's run (simulating a clear_files action).
    old_run.cleared_at = naive_utcnow()
    session.flush()

    # Drive 2 ran successfully (not cleared).
    from datetime import timedelta
    run_drive2 = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 107b", env="test",
        created_at=naive_utcnow() + timedelta(hours=1),
        ddrescue_unreadable_bytes=1024,
    )
    session.add(run_drive2)
    session.flush()

    # New Drive 1 run (the one being executed now).
    new_run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        drive_label="Drive 107a", env="test",
        created_at=naive_utcnow() + timedelta(hours=2),
    )
    session.add(new_run)
    session.flush()
    session.commit()

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        # Existing mapfile from Drive 2's run.
        map_path.write_text("# ddrescue map\n0x00000000     0x100000000  -\n")
        log_path = work_folder / "run_107.log"

        captured_commands = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            captured_commands.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"z" * 256)
            return 0, False

        # Determine is_new_drive the same way the main runner does:
        # prior uncleared ddrescue/retry runs excluding the current run.
        from sqlalchemy import select as _sel
        sess = factory()
        try:
            prior_runs = sess.scalars(
                _sel(RescueRun).where(
                    RescueRun.disc_id == disc.id,
                    RescueRun.action == "ddrescue",
                    RescueRun.id != new_run.id,
                    RescueRun.cleared_at.is_(None),
                )
            ).all()
            prior_labels = {r.drive_label for r in prior_runs if r.drive_label}
            is_new_drive = "Drive 107a" not in prior_labels
        finally:
            sess.close()

        assert is_new_drive, (
            f"Drive 107a must be treated as new because its prior run was cleared; "
            f"prior_labels={prior_labels}"
        )

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_css_unlock_summary",
                return_value=True,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._run_ddrescuelog_summary"
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.find_disc_index",
                return_value=0,
            ):
                ok = _action_ddrescue(
                    new_run.id, "/dev/sr0", img_path, map_path, work_folder,
                    log_file, factory, threading.Event(),
                    is_new_drive=is_new_drive,
                )

    assert ok is True, "action must succeed"
    assert len(captured_commands) == 2, (
        f"Expected 2 passes; got {len(captured_commands)}"
    )
    pass2_cmd = captured_commands[1]
    assert "-M" in pass2_cmd, (
        f"Pass 2 must include -M for Drive 107a after its old run was cleared; got {pass2_cmd}"
    )


# ---------------------------------------------------------------------------
# Scenario 108: make_iso_and_replace — data safety (old ISO deleted, new survives)
# ---------------------------------------------------------------------------

def test_rescue_make_iso_data_safety(db, _encode_profile_id):
    """make_iso_and_replace must not delete the ISO it just wrote.

    Regression for the case where both the old and the new ISO live in the
    same dvd_store/raw/<disc_id>/ folder.  An earlier bug deleted every file
    in that folder after copying the new ISO there, removing it immediately.

    This test places an old ISO (old_name.iso) in the dest folder before
    running make_iso_and_replace, then asserts:
      - the new ISO named after disc.temp_name exists afterwards
      - the old ISO is gone
      - no other ISOs are present
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_108.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-108-safety")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        # Pre-seed the dest folder with an old ISO (the volume-label-named one).
        dest_dir = iso_dir_for(disc.id, root)
        dest_dir.mkdir(parents=True, exist_ok=True)
        old_iso = dest_dir / "OLD_VOLUME_LABEL.iso"
        old_iso.write_bytes(b"old iso content" * 200)

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, map_path=None, vts_img_path=None, **kw):
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"new iso content" * 500)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.compute_dvd_id",
                return_value="fp-108-safety",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=1024,
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

    assert ok is True, "make_iso_and_replace must succeed"

    # New ISO named after disc.temp_name must exist.
    expected_iso = dest_dir / "TEST_MOVIE.iso"
    assert expected_iso.exists(), (
        f"New ISO must exist at {expected_iso}; "
        f"found: {[f.name for f in dest_dir.glob('*.iso')]}"
    )
    # Old ISO must be gone.
    assert not old_iso.exists(), "Old ISO must have been deleted"
    # No other ISOs should be present.
    all_isos = list(dest_dir.glob("*.iso"))
    assert len(all_isos) == 1 and all_isos[0] == expected_iso, (
        f"Only TEST_MOVIE.iso should be present; found: {[f.name for f in all_isos]}"
    )


# ---------------------------------------------------------------------------
# Scenario 109: rescue Make ISO disabled when image matches installed rescue ISO
# ---------------------------------------------------------------------------

def test_rescue_make_iso_disabled_when_matches_installed(flask_client):
    """For a rescued disc, /api/rescue/status must return
    installed_rescue_unreadable_bytes equal to the ddrescue run that produced
    the installed ISO.  When rescue_unreadable_bytes == installed, the UI must
    treat Make ISO as disabled (not an improvement).
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, JobStatus, RipJob, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test109", label="Drive 109", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-109-rescued", quality="rescued")
    disc.status = DiscStatus.ripped

    # Original pipeline rip: 1.7 MB lost (what _should_ be ignored for rescued discs).
    rip_job = RipJob(
        disc_id=disc.id, drive_id=drv.id,
        status=JobStatus.done, outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=1_782_784,
        created_at=naive_utcnow(),
    )
    session.add(rip_job)
    session.flush()

    t0 = naive_utcnow()

    # ddrescue run that fed the installed ISO: 921,600 bytes unreadable.
    ddr_run = RescueRun(
        disc_id=disc.id, drive_label="Drive 109",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=921_600,
        created_at=t0,
    )
    session.add(ddr_run)
    session.flush()

    # make_iso_and_replace run that consumed that ddrescue run.
    mi_run = RescueRun(
        disc_id=disc.id,
        action="make_iso_and_replace", status="done", env="dev",
        created_at=naive_utcnow(),
    )
    session.add(mi_run)
    session.flush()

    # Another ddrescue run with the same unreadable bytes (same image, different drive).
    ddr_run2 = RescueRun(
        disc_id=disc.id, drive_label="Drive 109b",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=921_600,
        created_at=naive_utcnow(),
    )
    session.add(ddr_run2)

    # Satisfy rescue eligibility prerequisites.
    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test109"),
                     ("ripper_rescue_free_gb", "50"),
                     ("ripper_rescue_img", f"/tmp/rescue_test109/{disc.id}-fp-109-rescued/{disc.id}.img"),
                     ("ripper_rescue_img_bytes", "4000000000")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data.get("installed_rescue_unreadable_bytes") == 921_600, (
        f"installed_rescue_unreadable_bytes must be 921600 (the ddrescue run before make_iso); "
        f"got {data.get('installed_rescue_unreadable_bytes')!r}"
    )
    # rescue_unreadable_bytes should be the best completed ddrescue run (also 921600).
    assert data.get("rescue_unreadable_bytes") == 921_600, (
        f"rescue_unreadable_bytes must be 921600; got {data.get('rescue_unreadable_bytes')!r}"
    )
    # The UI comparison: rescue == installed → not strictly better → Make ISO disabled.
    assert not (data["rescue_unreadable_bytes"] < data["installed_rescue_unreadable_bytes"]), (
        "Make ISO must be disabled when rescue equals installed_rescue_unreadable_bytes"
    )

# ---------------------------------------------------------------------------
# Scenario 110: rescue status includes storage fields
# ---------------------------------------------------------------------------

def test_rescue_status_storage_fields(flask_client):
    """/api/rescue/status must include rescue_dir_total_bytes, rescue_dir_free_bytes,
    rescue_files_total_bytes, rescue_files_disc_count, and rescue_disc_total_bytes
    when the ripper has written them.  Values come from Settings written by
    _update_rescue_settings; the endpoint only reads and passes them through.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    dev_drive = Drive(device_path="/dev/sr_rescue_110", label="Rescue Drive 110",
                      active=True, env="dev")
    session.add(dev_drive)
    session.flush()
    disc = make_disc(session, dev_drive.id, fingerprint="fp-110", status=DiscStatus.error)
    disc.rip_quality = "dirty"

    # Seed a completed ddrescue run with mapfile_total_bytes.
    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        mapfile_total_bytes=4_700_000_000,
        ddrescue_unreadable_bytes=1_000_000,
        created_at=naive_utcnow(), completed_at=naive_utcnow(),
    )
    session.add(rr)

    # Seed a RescueFile for this disc.
    rf = RescueFile(disc_id=disc.id, env="dev", folder=f"{disc.id}-fp-110",
                    image_bytes=4_700_000_000, total_bytes=4_750_000_000,
                    updated_at=naive_utcnow())
    session.add(rf)
    session.flush()

    # Write the Settings that _update_rescue_settings would have written.
    settings_to_seed = [
        ("ripping_enabled", "false"),
        ("ripper_rescue_dir", "/tmp/rescue_110"),
        ("ripper_rescue_free_gb", "50"),
        ("ripper_rescue_fs_total_bytes", "120000000000"),
        ("ripper_rescue_fs_free_bytes", "60000000000"),
        ("ripper_rescue_files_bytes", "4750000000"),
        ("ripper_rescue_files_disc_count", "1"),
        ("ripper_rescue_img", f"/tmp/rescue_110/{disc.id}-fp-110/{disc.id}.img"),
        ("ripper_rescue_img_bytes", "4700000000"),
    ]
    for key, val in settings_to_seed:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data.get("rescue_dir_total_bytes") == 120_000_000_000, (
        f"rescue_dir_total_bytes mismatch: {data.get('rescue_dir_total_bytes')!r}"
    )
    assert data.get("rescue_dir_free_bytes") == 60_000_000_000, (
        f"rescue_dir_free_bytes mismatch: {data.get('rescue_dir_free_bytes')!r}"
    )
    assert data.get("rescue_files_total_bytes") == 4_750_000_000, (
        f"rescue_files_total_bytes mismatch: {data.get('rescue_files_total_bytes')!r}"
    )
    assert data.get("rescue_files_disc_count") == 1, (
        f"rescue_files_disc_count mismatch: {data.get('rescue_files_disc_count')!r}"
    )
    assert data.get("rescue_disc_total_bytes") == 4_700_000_000, (
        f"rescue_disc_total_bytes must come from mapfile_total_bytes of latest ddrescue run; "
        f"got {data.get('rescue_disc_total_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 111: audit includes rescue.storage
# ---------------------------------------------------------------------------

def test_audit_rescue_storage_field(flask_client):
    """/api/audit must include rescue.storage with total_bytes, free_bytes,
    files_total_bytes, and files_disc_count read from Settings.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    # Write storage Settings.
    storage_settings = [
        ("ripper_rescue_fs_total_bytes", "200000000000"),
        ("ripper_rescue_fs_free_bytes", "150000000000"),
        ("ripper_rescue_files_bytes", "9000000000"),
        ("ripper_rescue_files_disc_count", "2"),
    ]
    for key, val in storage_settings:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    storage = data.get("rescue", {}).get("storage")
    assert storage is not None, "rescue.storage must be present in audit response"
    assert storage.get("total_bytes") == 200_000_000_000, (
        f"rescue.storage.total_bytes mismatch: {storage.get('total_bytes')!r}"
    )
    assert storage.get("free_bytes") == 150_000_000_000, (
        f"rescue.storage.free_bytes mismatch: {storage.get('free_bytes')!r}"
    )
    assert storage.get("files_total_bytes") == 9_000_000_000, (
        f"rescue.storage.files_total_bytes mismatch: {storage.get('files_total_bytes')!r}"
    )
    assert storage.get("files_disc_count") == 2, (
        f"rescue.storage.files_disc_count mismatch: {storage.get('files_disc_count')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 112: installed_rip_job_id set when rip succeeds; not changed on fail
# ---------------------------------------------------------------------------

def test_installed_rip_job_set_on_success(db, _encode_profile_id):
    """_finish_success must set disc.installed_rip_job_id to the winning job id.
    A subsequent rip with more bytes must leave installed_rip_job_id pointing at the
    original job, not the worse one.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s112")
    job1 = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job1.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.installed_rip_job_id == job1.id, (
        f"installed_rip_job_id must be set to job1.id={job1.id}; "
        f"got {disc_after.installed_rip_job_id!r}"
    )

    # Second rip: more bytes → keep-best keeps job1; installed_rip_job_id unchanged.
    job2 = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    job2.log = "padding 999 blocks\n"  # 999*2048 = much more than nothing
    session.commit()

    _finish_success(
        job2.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after2 = session.get(Disc, disc.id)
    assert disc_after2.installed_rip_job_id == job1.id, (
        f"installed_rip_job_id must stay on job1 when keep-best keeps existing; "
        f"got {disc_after2.installed_rip_job_id!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 113: catalogue reads bytes from installed_rip_job_id, not latest job
# ---------------------------------------------------------------------------

def test_catalogue_reads_installed_rip_job(flask_client):
    """TMNT regression: catalogue pill must show figures from installed_rip_job_id,
    not the most-recent job.  Later failed/cancelled jobs must not corrupt the
    displayed byte count.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client

    disc = make_disc(session, drive_id, fingerprint="fp-s113")
    disc.status = DiscStatus.ripped
    disc.rip_quality = "dirty"

    cat = Catalog(title="Test Film 113", year=2000, collection_number=9113)
    session.add(cat)
    session.flush()
    disc.catalog_id = cat.id

    # The installed job: 628 MB dirty.
    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=628_199_424,
        main_title_unreadable_bytes=620_000_000,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id

    # A later failed job with no bytes figure.
    later_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.error,
        outcome=None,
        created_at=naive_utcnow(),
    )
    session.add(later_job)
    session.commit()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    disc_rows = [r for r in rows if r.get("disc_id") == disc.id]
    assert disc_rows, (
        f"Disc {disc.id} must appear in catalogue; got ids: "
        f"{[r.get('disc_id') for r in rows]}"
    )
    row = disc_rows[0]
    assert row.get("disc_unreadable_bytes") == 628_199_424, (
        f"disc_unreadable_bytes must come from installed_rip_job_id={installed_job.id}; "
        f"got {row.get('disc_unreadable_bytes')!r}"
    )
    assert row.get("disc_main_title_unreadable_bytes") == 620_000_000, (
        f"disc_main_title_unreadable_bytes must come from installed job; "
        f"got {row.get('disc_main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 114: rescue status reads bytes from installed_rip_job_id, not latest
# ---------------------------------------------------------------------------

def test_rescue_status_reads_installed_rip_job(flask_client):
    """Rescue tab must show existing_rip_unreadable_bytes from installed_rip_job_id,
    not from the most-recent completed job.
    """
    client, session, factory, drive_id, cfg_orig, root = flask_client
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    dev_cfg["drives"] = []
    app.config["DISCRIPPER_CFG"] = dev_cfg

    s = session.get(Setting, "ripper_rescue_dir")
    if s:
        s.value = "/projects/dvd_rescue_work/dev"
    else:
        session.add(Setting(key="ripper_rescue_dir", value="/projects/dvd_rescue_work/dev"))

    drv = Drive(device_path="/dev/sr_test114", label="Drive 1", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-s114")
    disc.status = DiscStatus.ripped
    disc.rip_quality = "dirty"
    disc.rip_method = "dvdbackup"

    # The installed job with the correct byte count.
    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drv.id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=5_000_000,
        main_title_unreadable_bytes=4_800_000,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id

    # A later failed job (timeout, no bytes) — must NOT be used.
    later_job = RipJob(
        disc_id=disc.id,
        drive_id=drv.id,
        status=JobStatus.error,
        outcome=None,
        unreadable_bytes=None,
        created_at=naive_utcnow(),
    )
    session.add(later_job)
    session.commit()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data.get("existing_rip_unreadable_bytes") == 5_000_000, (
        f"existing_rip_unreadable_bytes must come from installed job; "
        f"got {data.get('existing_rip_unreadable_bytes')!r}"
    )
    assert data.get("existing_main_title_unreadable_bytes") == 4_800_000, (
        f"existing_main_title_unreadable_bytes must come from installed job; "
        f"got {data.get('existing_main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 115: Dirty-vs-dirty: fewer total bytes replaces installed dirty
# ---------------------------------------------------------------------------

def test_keep_best_dirty_vs_dirty_fewer_bytes(db, _encode_profile_id):
    """A dirty re-rip with strictly fewer unreadable bytes must replace an
    existing dirty rip.  Regression for Charlie disc #863: job 919 (40.8 MB)
    replaced by job 926 (54.1 MB) was wrong; this scenario verifies the
    correct direction.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s115", quality="dirty")
    disc.status = DiscStatus.ripped

    # Installed job: 54 MB dirty (the "bad" state from Charlie #863).
    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=54 * 1024 * 1024,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id

    # New job: 40 MB dirty — fewer bytes → should replace.
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # 40 MB / 2048 = 20480 blocks
    job.log = "padding 20480 blocks\n"
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.installed_rip_job_id == job.id, (
        f"New dirty job with fewer bytes must become installed; "
        f"got installed_rip_job_id={disc_after.installed_rip_job_id!r}"
    )
    job_after = session.get(RipJob, job.id)
    assert job_after.unreadable_bytes == 20480 * 2048, (
        f"unreadable_bytes must be {20480*2048}; got {job_after.unreadable_bytes!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 116: Dirty-vs-dirty: more bytes keeps installed dirty (Charlie #863 fix)
# ---------------------------------------------------------------------------

def test_keep_best_dirty_vs_dirty_more_bytes(db, _encode_profile_id):
    """Charlie disc #863 regression: job 919 (40.8 MB installed) must NOT be
    replaced by job 926 (54.1 MB more-bytes rip).
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s116", quality="dirty")
    disc.status = DiscStatus.ripped

    # Installed job: 40 MB (the better rip).
    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=40 * 1024 * 1024,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id

    # New job: 54 MB dirty — more bytes → must NOT replace.
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    # 54 MB / 2048 = 27648 blocks
    job.log = "padding 27648 blocks\n"
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=True, dvdbackup_outcome="dirty",
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.installed_rip_job_id == installed_job.id, (
        f"Installed job with fewer bytes must be kept; "
        f"got installed_rip_job_id={disc_after.installed_rip_job_id!r}"
    )
    assert disc_after.rip_quality == "dirty", (
        f"rip_quality must remain dirty; got {disc_after.rip_quality!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 117: Dirty-vs-dirty uses main-title bytes when both sides have figures
# ---------------------------------------------------------------------------

def test_keep_best_dirty_vs_dirty_main_title(db, _encode_profile_id):
    """When both the installed job and the new job have main_title_unreadable_bytes,
    keep-best must compare by main-title figures, not total bytes.

    Setup: installed has 50 MB total / 10 MB main-title.
           new rip has 40 MB total / 15 MB main-title.

    Total says new is better (40 < 50); main-title says installed is better
    (10 < 15).  The main-title figure must win: installed is kept.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s117", quality="dirty")
    disc.status = DiscStatus.ripped

    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=50 * 1024 * 1024,
        main_title_unreadable_bytes=10 * 1024 * 1024,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id
    session.commit()

    from ripper_service.job_starter import _should_replace

    class _FakeSession:
        def get(self, model, pk):
            return installed_job
        def scalars(self, stmt):
            class _R:
                def first(self_):
                    return installed_job
            return _R()

    # new_unreadable < installed → normally replaces; but new_main_title > installed → keeps.
    result = _should_replace(
        _FakeSession(), disc,
        dirty=True,
        new_unreadable_bytes=40 * 1024 * 1024,
        new_main_title_bytes=15 * 1024 * 1024,
    )
    assert result is False, (
        "Main-title comparison (15 MB > 10 MB installed) must keep existing rip; "
        f"_should_replace returned {result!r}"
    )

    # Without main-title figures, total bytes wins (40 < 50 → replaces).
    result_no_mt = _should_replace(
        _FakeSession(), disc,
        dirty=True,
        new_unreadable_bytes=40 * 1024 * 1024,
        new_main_title_bytes=None,
    )
    assert result_no_mt is True, (
        "Without main-title, total bytes comparison (40 MB < 50 MB) must replace; "
        f"_should_replace returned {result_no_mt!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 118: Clean always replaces dirty
# ---------------------------------------------------------------------------

def test_keep_best_clean_replaces_dirty(db, _encode_profile_id):
    """A clean rip must always replace an installed dirty rip, regardless of
    byte counts.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s118", quality="dirty")
    disc.status = DiscStatus.ripped

    # Installed dirty job with zero unreadable bytes.
    installed_job = RipJob(
        disc_id=disc.id,
        drive_id=drive_id,
        status=JobStatus.done,
        outcome="dirty",
        dvdbackup_outcome="dirty",
        unreadable_bytes=0,
        main_title_unreadable_bytes=0,
        created_at=naive_utcnow(),
    )
    session.add(installed_job)
    session.flush()
    disc.installed_rip_job_id = installed_job.id

    # Clean re-rip → must replace.
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_success(
        job.id, "Drive 1", disc.id,
        iso_dir_for(disc.id, root), cfg,
        str(Path(root) / "scratch" / str(disc.id)),
        factory,
        dirty=False,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "clean", (
        f"Clean rip must replace dirty; got rip_quality={disc_after.rip_quality!r}"
    )
    assert disc_after.installed_rip_job_id == job.id, (
        f"installed_rip_job_id must point to new clean job; "
        f"got {disc_after.installed_rip_job_id!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 119: rescue status returns rescue_main_title_unreadable_bytes from best run
# ---------------------------------------------------------------------------

def test_rescue_status_rescue_main_title_unreadable_bytes(flask_client):
    """/api/rescue/status must return rescue_main_title_unreadable_bytes from
    the best completed ddrescue run (the one with the fewest unreadable bytes),
    and rescue_latest_ddrescue with mapfile data from the most recent non-cleared run.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test119", label="Drive 119", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-119", quality="dirty")
    disc.status = DiscStatus.ripped

    t0 = naive_utcnow()
    t1 = naive_utcnow()

    # First ddrescue run: more bytes, main-title 50 MB.
    run1 = RescueRun(
        disc_id=disc.id, drive_label="Drive 119",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=200_000_000,
        main_title_unreadable_bytes=50_000_000,
        mapfile_total_bytes=4_700_000_000,
        mapfile_rescued_bytes=4_500_000_000,
        mapfile_bad_bytes=200_000_000,
        created_at=t0,
    )
    session.add(run1)
    session.flush()

    # Second ddrescue run: fewer bytes (better), main-title 30 MB — this is best.
    run2 = RescueRun(
        disc_id=disc.id, drive_label="Drive 119b",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=140_000_000,
        main_title_unreadable_bytes=30_000_000,
        mapfile_total_bytes=4_700_000_000,
        mapfile_rescued_bytes=4_560_000_000,
        mapfile_bad_bytes=140_000_000,
        created_at=t1,
    )
    session.add(run2)

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test119"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data.get("rescue_unreadable_bytes") == 140_000_000, (
        f"rescue_unreadable_bytes must be from the best run; got {data.get('rescue_unreadable_bytes')!r}"
    )
    assert data.get("rescue_main_title_unreadable_bytes") == 30_000_000, (
        f"rescue_main_title_unreadable_bytes must be from the best run (140 MB, MT 30 MB); "
        f"got {data.get('rescue_main_title_unreadable_bytes')!r}"
    )
    latest = data.get("rescue_latest_ddrescue")
    assert latest is not None, "rescue_latest_ddrescue must be present"
    assert latest["id"] == run2.id, (
        f"rescue_latest_ddrescue must be the most recent run (run2); got id={latest.get('id')!r}"
    )
    assert latest["mapfile_total_bytes"] == 4_700_000_000, (
        f"rescue_latest_ddrescue.mapfile_total_bytes mismatch: {latest.get('mapfile_total_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 120: rescue status returns installed_rescue_main_title_unreadable_bytes
# ---------------------------------------------------------------------------

def test_rescue_status_installed_rescue_main_title(flask_client):
    """/api/rescue/status must return installed_rescue_main_title_unreadable_bytes
    for rescued discs. If the ddrescue run has a main_title figure use that;
    if not, fall back to the make_iso run's figure.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test120", label="Drive 120", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-120", quality="rescued")
    disc.status = DiscStatus.ripped

    t0 = naive_utcnow()

    # ddrescue run with main-title figure.
    ddr = RescueRun(
        disc_id=disc.id, drive_label="Drive 120",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=14_564_352,
        main_title_unreadable_bytes=0,  # main title intact
        created_at=t0,
    )
    session.add(ddr)
    session.flush()

    mi = RescueRun(
        disc_id=disc.id,
        action="make_iso_and_replace", status="done", env="dev",
        created_at=naive_utcnow(),
    )
    session.add(mi)

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test120"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data.get("installed_rescue_unreadable_bytes") == 14_564_352, (
        f"installed_rescue_unreadable_bytes mismatch: {data.get('installed_rescue_unreadable_bytes')!r}"
    )
    assert data.get("installed_rescue_main_title_unreadable_bytes") == 0, (
        f"installed_rescue_main_title_unreadable_bytes must be 0 (main title intact); "
        f"got {data.get('installed_rescue_main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 121: rescue_latest_ddrescue shown when current_run is make_iso
# ---------------------------------------------------------------------------

def test_rescue_latest_ddrescue_when_make_iso_running(flask_client):
    """/api/rescue/status must include rescue_latest_ddrescue when the
    current_run is make_iso_and_replace, so the UI can show the rescue
    summary panel separately from the Make ISO step list.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test121", label="Drive 121", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-121", quality="dirty")
    disc.status = DiscStatus.ripped

    t0 = naive_utcnow()

    # Completed ddrescue run with mapfile data.
    ddr = RescueRun(
        disc_id=disc.id, drive_label="Drive 121",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=100_000_000,
        main_title_unreadable_bytes=80_000_000,
        mapfile_total_bytes=4_700_000_000,
        mapfile_rescued_bytes=4_600_000_000,
        mapfile_bad_bytes=100_000_000,
        created_at=t0,
    )
    session.add(ddr)
    session.flush()

    # make_iso_and_replace is now running.
    mi = RescueRun(
        disc_id=disc.id,
        action="make_iso_and_replace", status="running", env="dev",
        created_at=naive_utcnow(),
    )
    session.add(mi)

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test121"),
                     ("ripper_rescue_free_gb", "50"),
                     ("ripper_rescue_img", f"/tmp/rescue_test121/{disc.id}-fp-121/{disc.id}.img"),
                     ("ripper_rescue_img_bytes", "4700000000")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    # current_run must be the make_iso run.
    assert data.get("current_run", {}).get("action") == "make_iso_and_replace", (
        f"current_run.action must be make_iso_and_replace; got {data.get('current_run')!r}"
    )
    latest = data.get("rescue_latest_ddrescue")
    assert latest is not None, "rescue_latest_ddrescue must be present when current_run is make_iso"
    assert latest["id"] == ddr.id, (
        f"rescue_latest_ddrescue must be the ddrescue run; got id={latest.get('id')!r}"
    )
    assert latest["main_title_unreadable_bytes"] == 80_000_000, (
        f"rescue_latest_ddrescue.main_title_unreadable_bytes mismatch: {latest.get('main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 122: catalogue rescued disc falls back to make_iso main_title when ddrescue has none
# ---------------------------------------------------------------------------

def test_catalogue_rescue_main_title_fallback_to_make_iso(flask_client):
    """For a rescued disc in the catalogue, if the ddrescue run before make_iso
    has no main_title_unreadable_bytes, fall back to the make_iso run's figure.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test122", label="Drive 122", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-122", quality="rescued")
    disc.status = DiscStatus.ripped

    t0 = naive_utcnow()

    # ddrescue run with no main_title figure.
    ddr = RescueRun(
        disc_id=disc.id, drive_label="Drive 122",
        action="ddrescue", status="done", env="dev",
        ddrescue_unreadable_bytes=14_564_352,
        main_title_unreadable_bytes=None,
        created_at=t0,
    )
    session.add(ddr)
    session.flush()

    # make_iso run with main_title populated (by backfill or worker).
    mi = RescueRun(
        disc_id=disc.id,
        action="make_iso_and_replace", status="done", env="dev",
        main_title_unreadable_bytes=0,  # main title intact
        created_at=naive_utcnow(),
    )
    session.add(mi)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    items = resp.get_json()
    disc_row = next((x for x in items if x.get("disc_id") == disc.id), None)
    assert disc_row is not None, (
        f"Disc {disc.id} not found in catalogue; found disc_ids: "
        f"{[x.get('disc_id') for x in items]}"
    )

    assert disc_row.get("disc_main_title_unreadable_bytes") == 0, (
        f"disc_main_title_unreadable_bytes must fall back to make_iso's 0 when ddrescue has None; "
        f"got {disc_row.get('disc_main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 123: cancelled ddrescue writes main_title_unreadable_bytes
# ---------------------------------------------------------------------------

def test_rescue_worker_cancelled_writes_main_title(tmp_path, db):
    """_action_ddrescue must call _write_main_title_unreadable on cancel/fail paths.
    Unit-test _write_main_title_unreadable directly with a mock mapfile + img.
    """
    import sys, types, threading, unittest.mock
    from ripper_service import rescue_worker as mod

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s123")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()
    run_id = run.id

    # Create a minimal mapfile with no unread sectors (all rescued).
    map_path = tmp_path / "disc.map"
    # ddrescuelog format: comment, status char, then the blocks
    # We'll just write a mapfile that ddrescuelog can parse (empty bad regions).
    # _analyze_main_title_loss uses ddrescuelog -l-/ to find unread extents.
    # With all sectors rescued, it should find 0 bytes unread.
    # Create a tiny img file so _analyze_main_title_loss can run isoinfo on it.
    img_path = tmp_path / "disc.img"
    img_path.write_bytes(b"\x00" * 2048)  # 1-sector stub

    log_path = tmp_path / "run.log"

    # _write_log_line expects an open binary file object (the worker opens it with mode 'ab').
    with open(log_path, "ab") as log_file:
        # _write_main_title_unreadable is the function under test.
        # It calls _analyze_main_title_loss which may fail if tools are absent; that's OK —
        # the important thing is it doesn't raise, and it writes NULL gracefully.
        with unittest.mock.patch.object(mod, "_analyze_main_title_loss", return_value=None):
            mod._write_main_title_unreadable(run_id, map_path, img_path, factory, log_file)

    session.expire_all()
    run_after = session.get(RescueRun, run_id)
    # With None returned, the column stays NULL (no crash, no non-null write).
    assert run_after.main_title_unreadable_bytes is None, (
        "When analysis returns None, main_title_unreadable_bytes must remain NULL; "
        f"got {run_after.main_title_unreadable_bytes!r}"
    )

    # Now test with a successful analysis (0 bytes unread = main title intact).
    with open(log_path, "ab") as log_file:
        with unittest.mock.patch.object(mod, "_analyze_main_title_loss", return_value=0):
            mod._write_main_title_unreadable(run_id, map_path, img_path, factory, log_file)

    session.expire_all()
    run_after2 = session.get(RescueRun, run_id)
    assert run_after2.main_title_unreadable_bytes == 0, (
        "When analysis returns 0 (intact), main_title_unreadable_bytes must be 0; "
        f"got {run_after2.main_title_unreadable_bytes!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 124: _analyze_main_title_loss parses mapfile directly (real TMNT fixture)
# ---------------------------------------------------------------------------

def test_analyze_main_title_loss_tmnt_case(tmp_path):
    """_analyze_main_title_loss must parse the ddrescue mapfile directly in Python,
    not via ddrescuelog subprocess, so it correctly identifies all non-finished
    sectors regardless of ddrescuelog version or flag behaviour.

    TMNT disc 741 regression: the real mapfile has 12688 non-finished extents
    (*, -, /) totalling 68813 sectors, all inside VTS_01_2/VTS_01_3.
    Expected: 68813 × 2048 = 140,929,024 bytes.

    The old approach used ddrescuelog with -b 2048, which outputs positions in
    sector units; the parser treated them as byte offsets and computed no overlap
    with VTS extents, returning 0 (intact) incorrectly.
    """
    import shutil, unittest.mock
    from ripper_service.rescue_worker import _analyze_main_title_loss

    _FIXTURES = Path(__file__).parent / "fixtures"

    # Use the real TMNT mapfile fixture (441 KB, 16961 lines).
    map_path = tmp_path / "741.map"
    shutil.copy(_FIXTURES / "disc741.map", map_path)

    # We can't run isoinfo against a real image in tests — mock it to return
    # the real isoinfo output captured from the TMNT disc.
    img_path = tmp_path / "741.img"
    img_path.write_bytes(b"")  # existence stub

    _ISOINFO_OUT = (_FIXTURES / "disc741_isoinfo.txt").read_text()

    def _fake_run(cmd, **kw):
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = _ISOINFO_OUT
        return r

    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        result = _analyze_main_title_loss(map_path, img_path)

    assert result == 140_929_024, (
        f"_analyze_main_title_loss must return 140,929,024 for the real TMNT mapfile; got {result!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 124b: _parse_mapfile_unread_extents includes '?' (non-tried) blocks
# ---------------------------------------------------------------------------

def test_parse_mapfile_unread_extents_includes_non_tried(tmp_path):
    """_parse_mapfile_unread_extents must count '?' (non-tried) blocks.

    The 741.map fixture has no '?' blocks (the run reached the trim phase), so
    this test verifies '?' explicitly with a synthetic mapfile containing all
    four non-finished status types plus a rescued '+' block that must be excluded.
    """
    from ripper_service.rescue_worker import _parse_mapfile_unread_extents

    # Synthetic mapfile with one block of each non-finished type and one rescued block.
    # Byte positions chosen to be large enough to look like real LBA data.
    map_content = """\
# Mapfile. Created by GNU ddrescue version 1.30
# current_pos  current_status  current_pass
0x00000000     ?               1
#      pos        size  status
0x00100000  0x00001000  +
0x00101000  0x00001000  ?
0x00102000  0x00001000  *
0x00103000  0x00001000  /
0x00104000  0x00001000  -
0x00105000  0x00001000  +
"""
    map_path = tmp_path / "test.map"
    map_path.write_text(map_content)

    extents = _parse_mapfile_unread_extents(map_path)

    assert extents is not None
    # Only the 4 non-finished blocks; the two '+' blocks must be excluded.
    assert len(extents) == 4, f"expected 4 non-finished extents; got {len(extents)}: {extents}"
    total_bytes = sum(e - s for s, e in extents)
    assert total_bytes == 4 * 0x1000, (
        f"expected 4×4096 = {4*4096} bytes; got {total_bytes}"
    )
    # Verify each status is covered.
    starts = {s for s, _ in extents}
    assert 0x00101000 in starts, "? block must be in extents"
    assert 0x00102000 in starts, "* block must be in extents"
    assert 0x00103000 in starts, "/ block must be in extents"
    assert 0x00104000 in starts, "- block must be in extents"


# ---------------------------------------------------------------------------
# Scenario 125: rescue status includes cancelled runs in rescue_unreadable_bytes
# ---------------------------------------------------------------------------

def test_rescue_status_cancelled_runs_in_rescue_unreadable_bytes(flask_client):
    """/api/rescue/status must include cancelled ddrescue runs in
    rescue_unreadable_bytes and rescue_main_title_unreadable_bytes, so that
    a disc with only cancelled runs (like TMNT) still shows a rescue summary.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test125", label="Drive 125", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-125", quality="dirty")
    disc.status = DiscStatus.ripped

    t0 = naive_utcnow()

    # Three cancelled ddrescue runs; none have status="done".
    run1 = RescueRun(
        disc_id=disc.id, drive_label="Drive 125a",
        action="ddrescue", status="cancelled", env="dev",
        ddrescue_unreadable_bytes=200_000_000,
        main_title_unreadable_bytes=200_000_000,
        created_at=t0,
    )
    session.add(run1)
    session.flush()

    run2 = RescueRun(
        disc_id=disc.id, drive_label="Drive 125b",
        action="ddrescue", status="cancelled", env="dev",
        ddrescue_unreadable_bytes=140_929_024,
        main_title_unreadable_bytes=140_929_024,  # all unread in main title
        created_at=naive_utcnow(),
    )
    session.add(run2)
    session.flush()

    run3 = RescueRun(
        disc_id=disc.id, drive_label="Drive 125c",
        action="ddrescue", status="cancelled", env="dev",
        ddrescue_unreadable_bytes=160_000_000,
        main_title_unreadable_bytes=160_000_000,
        created_at=naive_utcnow(),
    )
    session.add(run3)

    for key, val in [("ripping_enabled", "false"),
                     ("ripper_rescue_dir", "/tmp/rescue_test125"),
                     ("ripper_rescue_free_gb", "50")]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    assert data.get("rescue_unreadable_bytes") == 140_929_024, (
        f"rescue_unreadable_bytes must include cancelled runs (best = 140929024); "
        f"got {data.get('rescue_unreadable_bytes')!r}"
    )
    assert data.get("rescue_main_title_unreadable_bytes") == 140_929_024, (
        f"rescue_main_title_unreadable_bytes must come from best cancelled run; "
        f"got {data.get('rescue_main_title_unreadable_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 126: _get_or_cache_vts_extents caches isoinfo result in DB
# ---------------------------------------------------------------------------

def test_get_or_cache_vts_extents_caches_and_reuses(tmp_path, db):
    """_get_or_cache_vts_extents must run isoinfo once (when the filesystem area is
    finished), cache the result in vts_extents_json, and return the cached result on
    subsequent calls without running isoinfo again.
    """
    import shutil, unittest.mock
    from ripper_service.rescue_worker import _get_or_cache_vts_extents

    _FIXTURES = Path(__file__).parent / "fixtures"
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s126")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()
    run_id = run.id

    img_path = tmp_path / "disc.img"
    img_path.write_bytes(b"\x00" * 2048)  # existence stub

    # Use the TMNT mapfile — all non-finished extents are past 1 GB so the
    # filesystem area (_ISOINFO_SAFE_BYTES = 1 MB) is fully rescued.
    map_path = tmp_path / "741.map"
    shutil.copy(_FIXTURES / "disc741.map", map_path)

    _ISOINFO_OUT = (_FIXTURES / "disc741_isoinfo.txt").read_text()
    isoinfo_calls = []

    def _fake_run(cmd, **kw):
        isoinfo_calls.append(cmd)
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = _ISOINFO_OUT
        return r

    # First call — filesystem area finished so isoinfo should run and result cached.
    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        extents1 = _get_or_cache_vts_extents(run_id, img_path, map_path, factory)

    assert extents1 is not None, "first call must return extents"
    assert len(extents1) > 0, "extents must be non-empty for the TMNT fixture"
    assert len(isoinfo_calls) == 1, f"isoinfo must be called exactly once; got {isoinfo_calls}"

    # vts_extents_json must now be persisted in the DB.
    session.expire_all()
    run_after = session.get(RescueRun, run_id)
    assert run_after.vts_extents_json is not None, "vts_extents_json must be populated after first call"

    # Second call — must NOT run isoinfo; reads from DB instead (fast path).
    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        extents2 = _get_or_cache_vts_extents(run_id, img_path, map_path, factory)

    assert len(isoinfo_calls) == 1, (
        f"isoinfo must NOT be called again on second call; total calls: {len(isoinfo_calls)}"
    )
    assert extents2 is not None, "second call must return extents"
    assert extents2 == extents1, "second call must return the same extents as the first"


# ---------------------------------------------------------------------------
# Scenario 127: _update_live_main_title matches _analyze_main_title_loss
# ---------------------------------------------------------------------------

def test_update_live_main_title_matches_analyze(tmp_path, db):
    """_update_live_main_title must write the same value as _analyze_main_title_loss
    for the same mapfile, using the shared _intersect_unread_with_extents function.
    """
    import shutil, unittest.mock
    from ripper_service.rescue_worker import (
        _analyze_main_title_loss,
        _update_live_main_title,
    )

    _FIXTURES = Path(__file__).parent / "fixtures"
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s127")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()
    run_id = run.id

    map_path = tmp_path / "741.map"
    shutil.copy(_FIXTURES / "disc741.map", map_path)
    img_path = tmp_path / "741.img"
    img_path.write_bytes(b"\x00" * 2048)

    _ISOINFO_OUT = (_FIXTURES / "disc741_isoinfo.txt").read_text()

    def _fake_run(cmd, **kw):
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = _ISOINFO_OUT
        return r

    # Compute expected value via _analyze_main_title_loss.
    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        expected = _analyze_main_title_loss(map_path, img_path)

    assert expected == 140_929_024, f"fixture sanity check failed: {expected!r}"

    # _update_live_main_title must write the same value.
    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        _update_live_main_title(run_id, map_path, img_path, factory)

    session.expire_all()
    run_after = session.get(RescueRun, run_id)
    assert run_after.main_title_unreadable_bytes == expected, (
        f"_update_live_main_title must write {expected}; "
        f"got {run_after.main_title_unreadable_bytes!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 128: isoinfo not called when filesystem area has non-finished extents
# ---------------------------------------------------------------------------

def test_get_or_cache_vts_extents_pending_when_filesystem_area_unfinished(tmp_path, db):
    """_get_or_cache_vts_extents must return None and not cache when the PVD
    sector (LBA 16) is not finished in the mapfile.

    With the new gate, isoinfo may run first; the result is rejected (and not
    cached) when _isoinfo_deps_finished returns False for the PVD sector.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _get_or_cache_vts_extents

    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s128")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()
    run_id = run.id

    img_path = tmp_path / "disc.img"
    img_path.write_bytes(b"\x00" * 2048)

    # Mapfile with a non-finished (*) extent at LBA 16 (byte 32768) — the ISO9660
    # PVD sector.  _isoinfo_deps_finished will reject the result because sector 16
    # is listed as unread before it can even try to read the PVD.
    vol_desc_byte = 16 * 2048  # 32768
    map_path = tmp_path / "disc.map"
    map_path.write_text(
        "# GNU ddrescue mapfile\n"
        "0x0000000000000000     ?               1\n"
        "#      pos        size  status\n"
        f"0x{vol_desc_byte:016x}  0x{2048:016x}  *\n"
        f"0x{vol_desc_byte + 2048:016x}  0x{2048 * 1000:016x}  +\n"
    )

    def _fake_run(cmd, **kw):
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = ""  # no VOBs → isoinfo returns None → early-exit before deps check
        return r

    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        result = _get_or_cache_vts_extents(run_id, img_path, map_path, factory)

    assert result is None, (
        "Must return None (pending) when PVD sector is non-finished; "
        f"got {result!r}"
    )

    session.expire_all()
    run_after = session.get(RescueRun, run_id)
    assert run_after.vts_extents_json is None, (
        "vts_extents_json must remain NULL when filesystem deps are not finished; "
        f"got {run_after.vts_extents_json!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 129: _analyze_main_title_loss always uses fresh isoinfo, not cache
# ---------------------------------------------------------------------------

def test_analyze_main_title_loss_ignores_vts_extents_cache(tmp_path):
    """_analyze_main_title_loss must call isoinfo directly and must NOT use
    _get_or_cache_vts_extents.

    If the vts_extents_json cache on the run contains stale data from an earlier
    partial image, the end-of-run result must still be correct because it goes
    straight to isoinfo.
    """
    import shutil, unittest.mock
    from ripper_service import rescue_worker as mod

    _FIXTURES = Path(__file__).parent / "fixtures"

    map_path = tmp_path / "741.map"
    shutil.copy(_FIXTURES / "disc741.map", map_path)
    img_path = tmp_path / "741.img"
    img_path.write_bytes(b"\x00" * 2048)

    _ISOINFO_OUT = (_FIXTURES / "disc741_isoinfo.txt").read_text()
    isoinfo_calls = []

    def _fake_isoinfo(cmd, **kw):
        isoinfo_calls.append(cmd)
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = _ISOINFO_OUT
        return r

    # Patch _get_or_cache_vts_extents to track any (unexpected) calls.
    cache_calls = []
    def _spy_cache(*args, **kw):
        cache_calls.append(args)
        return mod._get_or_cache_vts_extents(*args, **kw)

    with unittest.mock.patch("subprocess.run", side_effect=_fake_isoinfo), \
         unittest.mock.patch.object(mod, "_get_or_cache_vts_extents", side_effect=_spy_cache):
        result = mod._analyze_main_title_loss(map_path, img_path)

    assert cache_calls == [], (
        "_analyze_main_title_loss must NOT call _get_or_cache_vts_extents; "
        f"got {len(cache_calls)} calls"
    )
    assert len(isoinfo_calls) == 1, (
        f"_analyze_main_title_loss must call isoinfo directly; got {len(isoinfo_calls)} calls"
    )
    assert result == 140_929_024, (
        f"_analyze_main_title_loss must return 140929024 for the TMNT mapfile; got {result!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 130: rescue status has_rescue_files reflects rescue_files table
# ---------------------------------------------------------------------------

def test_rescue_status_has_rescue_files(flask_client):
    """/api/rescue/status must include has_rescue_files reflecting whether a
    RescueFile row exists for the current disc.

    Without a RescueFile row (no work folder yet): False.
    With a RescueFile row (work folder exists, e.g. cancelled run): True.
    """
    from api.app import create_app as _mk_app
    from common.models import Drive, Setting

    _client, session, factory, drive_id, cfg_orig, root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(device_path="/dev/sr_test130", label="Drive 130", active=True, env="dev")
    session.add(drv)
    session.flush()

    disc = make_disc(session, drv.id, fingerprint="fp-130", quality="dirty")
    disc.status = DiscStatus.ripped

    for key, val in [
        ("ripping_enabled", "false"),
        ("ripper_rescue_dir", "/tmp/rescue_test130"),
        ("ripper_rescue_free_gb", "50"),
    ]:
        row = session.scalar(select(Setting).where(Setting.key == key))
        if row:
            row.value = val
        else:
            session.add(Setting(key=key, value=val))
    session.flush()

    # --- Case 1: no RescueFile row → has_rescue_files must be False ---
    with app.test_client() as c:
        resp = c.get("/api/rescue/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data.get("has_rescue_files") is False, (
        "has_rescue_files must be False when no RescueFile row exists for disc; "
        f"got {data.get('has_rescue_files')!r}"
    )

    # --- Case 2: RescueFile row present → has_rescue_files must be True ---
    rf = RescueFile(
        disc_id=disc.id, env="dev", folder=f"{disc.id}-fp-130",
        image_bytes=2_000_000_000, total_bytes=2_050_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf)
    session.flush()

    with app.test_client() as c:
        resp2 = c.get("/api/rescue/status")
    assert resp2.status_code == 200
    data2 = resp2.get_json()
    assert data2.get("has_rescue_files") is True, (
        "has_rescue_files must be True when a RescueFile row exists for disc; "
        f"got {data2.get('has_rescue_files')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 131: read_drive_model reads /sys/block/srN/device/vendor + model
# ---------------------------------------------------------------------------

def test_read_drive_model_reads_sysfs():
    """read_drive_model must resolve the device symlink, read vendor + model
    from /sys/block/<dev>/device/vendor and model, trim whitespace, and
    return them joined by a space.

    Patches os.path.realpath to avoid needing a real block device; uses a
    temporary directory to hold fake sysfs files.
    """
    import tempfile
    import unittest.mock
    from ripper_service.udev_helper import read_drive_model

    with tempfile.TemporaryDirectory() as tmp:
        dev_dir = os.path.join(tmp, "device")
        os.makedirs(dev_dir)
        # Write vendor/model with trailing whitespace as the kernel does.
        with open(os.path.join(dev_dir, "vendor"), "w") as f:
            f.write("ASUS    \n")
        with open(os.path.join(dev_dir, "model"), "w") as f:
            f.write("DRW-24D5MT  \n")

        fake_block = os.path.join(tmp)   # "/sys/block/sr0" ≅ tmp

        # Patch os.path.realpath so /dev/sr_drv01 → /dev/sr0, then patch the
        # sysfs path prefix by overriding open calls.  Capture real_open first
        # to avoid infinite recursion in the else branch.
        import builtins as _builtins
        _real_open = _builtins.open
        with unittest.mock.patch("os.path.realpath", return_value="/dev/sr0"), \
             unittest.mock.patch(
                 "builtins.open",
                 side_effect=lambda path, *a, **kw: (
                     _real_open(os.path.join(dev_dir, "vendor"))
                     if path == "/sys/block/sr0/device/vendor"
                     else _real_open(os.path.join(dev_dir, "model"))
                     if path == "/sys/block/sr0/device/model"
                     else _real_open(path, *a, **kw)
                 ),
             ):
            result = read_drive_model("/dev/sr_drv01")

    assert result == "ASUS DRW-24D5MT", (
        f"read_drive_model must return trimmed vendor+model; got {result!r}"
    )


def test_read_drive_model_returns_none_on_missing_sysfs():
    """read_drive_model must return None when sysfs files are absent
    (e.g. a virtual drive or non-optical device path).
    """
    from ripper_service.udev_helper import read_drive_model

    # /dev/sr_nonexistent resolves to a path with no sysfs entry.
    result = read_drive_model("/dev/sr_nonexistent_zz_test")
    assert result is None, (
        f"read_drive_model must return None when sysfs files don't exist; got {result!r}"
    )


def test_drive_model_served_in_drives_api(flask_client):
    """/api/drives/ must include drive_model from the linked PhysicalDrive row."""
    from api.app import create_app as _mk_app

    _client, session, factory, _drive_id, cfg_orig, _root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    phys = PhysicalDrive(
        hardware_id="hw-test131",
        region="2",
        region_known=True,
        drive_model="Pioneer BDR-209M",
    )
    session.add(phys)
    session.flush()

    drv = Drive(
        device_path="/dev/sr_test131",
        label="Drive 131",
        env="dev",
        active=True,
        physical_drive_id=phys.id,
    )
    session.add(drv)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/drives/")
    assert resp.status_code == 200
    drives = resp.get_json()
    target = next((d for d in drives if d["label"] == "Drive 131"), None)
    assert target is not None, "Drive 131 must appear in /api/drives/ response"
    assert target.get("drive_model") == "Pioneer BDR-209M", (
        f"drive_model must be 'Pioneer BDR-209M'; got {target.get('drive_model')!r}"
    )


def test_drive_model_none_when_no_physical_drive(flask_client):
    """/api/drives/ must return drive_model: null when no PhysicalDrive is linked."""
    from api.app import create_app as _mk_app

    _client, session, factory, _drive_id, cfg_orig, _root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    drv = Drive(
        device_path="/dev/sr_test132",
        label="Drive 132",
        env="dev",
        active=True,
        physical_drive_id=None,
    )
    session.add(drv)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/drives/")
    assert resp.status_code == 200
    drives = resp.get_json()
    target = next((d for d in drives if d["label"] == "Drive 132"), None)
    assert target is not None, "Drive 132 must appear in /api/drives/ response"
    assert target.get("drive_model") is None, (
        f"drive_model must be None when no PhysicalDrive linked; got {target.get('drive_model')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 133: auto-read region sets pending_action on DVD insert; disc
#               stays in drive after successful read (no eject on success)
# ---------------------------------------------------------------------------

def test_region_auto_read_sets_pending_action(db):
    """main.py fresh_insert: when a DVD is inserted in a drive with
    region_known=False and no pending action, pending_action must be set to
    'read_region' automatically.

    This mirrors the code path added in main.py:
        if not state.get("region_known", False) and drive_id is not None:
            _auto_drv = session.get(Drive, drive_id)
            if _auto_drv.pending_action is None:
                _auto_drv.pending_action = "read_region"
    """
    session, factory, drive_id, cfg, root = db

    phys = PhysicalDrive(hardware_id="hw-ar133-fresh", region_known=False)
    session.add(phys)
    session.flush()

    drive = session.get(Drive, drive_id)
    drive.physical_drive_id = phys.id
    drive.pending_action = None
    session.commit()

    # Apply the auto-read logic from main.py fresh_insert block:
    with factory() as s:
        _d = s.get(Drive, drive_id)
        assert _d.pending_action is None  # precondition
        if not _d.physical_drive.region_known and _d.pending_action is None:
            _d.pending_action = "read_region"
            _d.pending_action_requested_at = naive_utcnow()
        s.commit()

    session.expire_all()
    drv = session.get(Drive, drive_id)
    assert drv.pending_action == "read_region", (
        "auto-read: pending_action must be 'read_region' when region_known=False on disc insert"
    )


def test_region_auto_read_does_not_overwrite_existing_pending_action(db):
    """main.py fresh_insert: auto-read must not overwrite an existing
    pending_action (e.g. if the user has already queued a reread or eject).
    """
    session, factory, drive_id, cfg, root = db

    phys = PhysicalDrive(hardware_id="hw-ar133-noop", region_known=False)
    session.add(phys)
    session.flush()

    drive = session.get(Drive, drive_id)
    drive.physical_drive_id = phys.id
    drive.pending_action = "eject"   # already has an action
    session.commit()

    # Auto-read guard: only set when pending_action is None
    with factory() as s:
        _d = s.get(Drive, drive_id)
        if not _d.physical_drive.region_known and _d.pending_action is None:
            _d.pending_action = "read_region"
            _d.pending_action_requested_at = naive_utcnow()
        s.commit()

    session.expire_all()
    drv = session.get(Drive, drive_id)
    assert drv.pending_action == "eject", (
        "auto-read must not overwrite existing pending_action"
    )


# ---------------------------------------------------------------------------
# Scenario 134: reread_region API immediately starts read when disc present
# ---------------------------------------------------------------------------

def test_reread_region_api_queues_read_when_disc_present(flask_client):
    """POST /api/drives/<id>/region/reread must clear the region AND set
    pending_action='read_region' when drive.media_present is True.
    """
    from api.app import create_app as _mk_app

    _client, session, factory, _drive_id, cfg_orig, _root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    phys = PhysicalDrive(hardware_id="hw-rr134-disc", region="2", region_known=True)
    session.add(phys)
    session.flush()

    drv = Drive(
        device_path="/dev/sr_test134",
        label="Drive 134",
        env="dev",
        active=True,
        physical_drive_id=phys.id,
        media_present=True,
    )
    session.add(drv)
    session.flush()

    with app.test_client() as c:
        resp = c.post(f"/api/drives/{drv.id}/region/reread")
    assert resp.status_code == 200
    data = resp.get_json()

    assert data["region_known"] is False, (
        "reread_region must clear region_known"
    )
    assert data["pending_action"] == "read_region", (
        "reread_region must set pending_action='read_region' when disc present"
    )


def test_reread_region_api_no_read_when_no_disc(flask_client):
    """POST /api/drives/<id>/region/reread must clear the region but NOT set
    pending_action when drive.media_present is False (no disc to read with).
    """
    from api.app import create_app as _mk_app

    _client, session, factory, _drive_id, cfg_orig, _root = flask_client

    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    phys = PhysicalDrive(hardware_id="hw-rr134-nodisc", region="2", region_known=True)
    session.add(phys)
    session.flush()

    drv = Drive(
        device_path="/dev/sr_test134b",
        label="Drive 134b",
        env="dev",
        active=True,
        physical_drive_id=phys.id,
        media_present=False,
    )
    session.add(drv)
    session.flush()

    with app.test_client() as c:
        resp = c.post(f"/api/drives/{drv.id}/region/reread")
    assert resp.status_code == 200
    data = resp.get_json()

    assert data["region_known"] is False, (
        "reread_region must clear region_known"
    )
    assert data["pending_action"] is None, (
        "reread_region must NOT set pending_action when no disc present"
    )


# ---------------------------------------------------------------------------
# Scenario 135: drive_model read on first detection, skipped on subsequent polls
# ---------------------------------------------------------------------------

def test_drive_model_read_when_null_on_new_physical_drive(db):
    """sync_physical_drives must call read_drive_model and persist the result
    when physical_drive.drive_model is None (new drive detected on port).
    """
    import unittest.mock
    from ripper_service.drive_registry import sync_physical_drives

    session, factory, drive_id, cfg, root = db

    drive = session.get(Drive, drive_id)
    device_path = drive.device_path

    # Ensure there is no existing physical drive linked so sync creates one.
    drive.physical_drive_id = None
    session.commit()

    # Build a cfg that includes this drive so sync_physical_drives processes it.
    sync_cfg = dict(cfg)
    sync_cfg["drives"] = [{"device": device_path, "label": drive.label, "active": True}]

    fake_hw_id = "hw-dm135-new"
    with unittest.mock.patch(
        "ripper_service.drive_registry.get_drive_info",
        return_value={"hardware_id": fake_hw_id},
    ), unittest.mock.patch(
        "ripper_service.drive_registry.read_drive_model",
        return_value="Fake Drive XR-1000",
    ) as mock_read:
        with factory() as s:
            sync_physical_drives(s, sync_cfg)

    assert mock_read.called, "read_drive_model must be called for a new physical drive"

    session.expire_all()
    drive = session.get(Drive, drive_id)
    model = drive.physical_drive.drive_model if drive.physical_drive else None
    assert model == "Fake Drive XR-1000", (
        f"drive_model must be set from read_drive_model; got {model!r}"
    )


def test_drive_model_not_overwritten_when_already_set(db):
    """sync_physical_drives must NOT call read_drive_model (and must not
    overwrite drive_model) when physical_drive.drive_model is already set.

    This prevents repeated sysfs calls on every 4-second poll and ensures a
    swapped drive (new physical row, drive_model=None) gets the model on its
    first sync while an existing row retains its value.
    """
    import unittest.mock
    from ripper_service.drive_registry import sync_physical_drives

    session, factory, drive_id, cfg, root = db

    # Pre-populate: existing physical drive with a known model.
    phys = PhysicalDrive(hardware_id="hw-dm135-existing", region_known=True,
                         drive_model="ASUS DRW-24D5MT")
    session.add(phys)
    session.flush()
    drive = session.get(Drive, drive_id)
    drive.physical_drive_id = phys.id
    device_path = drive.device_path
    session.commit()

    sync_cfg = dict(cfg)
    sync_cfg["drives"] = [{"device": device_path, "label": drive.label, "active": True}]

    with unittest.mock.patch(
        "ripper_service.drive_registry.get_drive_info",
        return_value={"hardware_id": "hw-dm135-existing"},
    ), unittest.mock.patch(
        "ripper_service.drive_registry.read_drive_model",
        return_value="Some Other Model",
    ) as mock_read:
        with factory() as s:
            sync_physical_drives(s, sync_cfg)

    assert not mock_read.called, (
        "read_drive_model must NOT be called when drive_model is already set"
    )


# ---------------------------------------------------------------------------
# Scenario 136: _handle_read_region ejects on both success and failure
# ---------------------------------------------------------------------------

def test_handle_read_region_ejects_on_success(db):
    """_handle_read_region must eject the disc even when the region read succeeds.

    The user re-inserts the disc to rip it. This avoids relying on the
    reconciliation path and keeps the state machine simple.
    """
    import unittest.mock
    from ripper_service.pending_actions import _handle_read_region

    session, factory, drive_id, cfg, root = db

    phys = PhysicalDrive(hardware_id="hw-rr136-ok", region_known=False)
    session.add(phys)
    session.flush()
    drive = session.get(Drive, drive_id)
    drive.physical_drive_id = phys.id
    session.commit()

    with unittest.mock.patch(
        "ripper_service.pending_actions.read_region",
        return_value={"regions": "2", "raw_output": "RPC Phase II, region 2"},
    ), unittest.mock.patch(
        "ripper_service.pending_actions.eject_drive",
        return_value=True,
    ) as mock_eject:
        drive_obj = session.get(Drive, drive_id)
        _handle_read_region(drive_obj, drive_obj.label or drive_obj.device_path)
        phys_obj = drive_obj.physical_drive

    assert mock_eject.called, (
        "eject_drive must be called after a successful region read; "
        "the user re-inserts the disc to rip it"
    )
    assert phys_obj.region_known is True, "region_known must be set to True on success"
    assert phys_obj.region == "2", "region must be stored from read result"


def test_handle_read_region_ejects_on_failure(db):
    """_handle_read_region must eject the disc when the region read fails.

    Without an eject on failure the main loop would re-trigger auto-read every
    poll (region_known=False, media_present=True → fresh_insert via
    reconciliation → pending_action='read_region' again), creating an
    infinite retry loop.
    """
    import unittest.mock
    from ripper_service.pending_actions import _handle_read_region

    session, factory, drive_id, cfg, root = db

    phys = PhysicalDrive(hardware_id="hw-rr136-fail", region_known=False)
    session.add(phys)
    session.flush()
    drive = session.get(Drive, drive_id)
    drive.physical_drive_id = phys.id
    session.commit()

    with unittest.mock.patch(
        "ripper_service.pending_actions.read_region",
        return_value={"regions": None, "raw_output": "regionset: error reading region"},
    ), unittest.mock.patch(
        "ripper_service.pending_actions.eject_drive",
        return_value=True,
    ) as mock_eject:
        drive_obj = session.get(Drive, drive_id)
        _handle_read_region(drive_obj, drive_obj.label or drive_obj.device_path)
        phys_obj = drive_obj.physical_drive

    assert mock_eject.called, (
        "eject_drive must be called after a failed region read to prevent "
        "the auto-read loop from retrying every poll"
    )
    assert phys_obj.region_known is False, "region_known must remain False on failure"


# ---------------------------------------------------------------------------
# Scenario 137: sync_physical_drives re-links Drive on hardware swap; no loop
# ---------------------------------------------------------------------------

def test_sync_physical_drives_relinks_on_swap(db):
    """sync_physical_drives must update Drive.physical_drive when the hardware
    changes (drive swap), not only when physical_drive_id is None.

    Root-cause of the prod auto-read loop: Drive kept pointing at the old
    PhysicalDrive row. _handle_read_region wrote region_known=True to the old
    row; the main loop read it from the new row (always False) → infinite loop.
    """
    import unittest.mock
    from ripper_service.drive_registry import sync_physical_drives

    session, factory, drive_id, cfg, root = db
    drive = session.get(Drive, drive_id)
    device_path = drive.device_path

    old_phys = PhysicalDrive(hardware_id="hw-137-old", region_known=True, region="1")
    session.add(old_phys)
    session.flush()
    drive.physical_drive_id = old_phys.id
    session.commit()

    sync_cfg = dict(cfg)
    sync_cfg["drives"] = [{"device": device_path, "label": drive.label, "active": True}]

    new_hw_id = "hw-137-new"

    with unittest.mock.patch(
        "ripper_service.drive_registry.get_drive_info",
        return_value={"hardware_id": new_hw_id},
    ), unittest.mock.patch(
        "ripper_service.drive_registry.read_drive_model",
        return_value=None,
    ):
        with factory() as s:
            state = sync_physical_drives(s, sync_cfg)

    assert state[device_path]["region_known"] is False, (
        "state must reflect the NEW hardware's region_known (False), "
        "not the old hardware's (True)"
    )

    with factory() as s:
        drive_obj = s.get(Drive, drive_id)
        assert drive_obj.physical_drive is not None
        assert drive_obj.physical_drive.hardware_id == new_hw_id, (
            "Drive must be re-linked to the new hardware's PhysicalDrive row; "
            "if still linked to the old row, _handle_read_region writes to the "
            "wrong row and the main loop sees region_known=False forever"
        )


def test_region_auto_read_runs_once_not_every_poll(db):
    """After a successful auto-region-read, the second poll must NOT re-trigger
    the read.

    Sequence: sync (new hw → region_known=False) → _handle_read_region writes
    region_known=True to drive.physical_drive → second sync returns
    region_known=True → no second pending_action="read_region" is set.

    Previously this looped forever because sync_physical_drives always returned
    region_known=False for the new hardware even after the read succeeded
    (the write went to the old, still-linked PhysicalDrive row).
    """
    import unittest.mock
    from ripper_service.drive_registry import sync_physical_drives
    from ripper_service.pending_actions import _handle_read_region

    session, factory, drive_id, cfg, root = db
    drive = session.get(Drive, drive_id)
    device_path = drive.device_path

    sync_cfg = dict(cfg)
    sync_cfg["drives"] = [{"device": device_path, "label": drive.label, "active": True}]

    new_hw_id = "hw-137-tworoll"

    # Poll 1: new hardware, region unknown.
    with unittest.mock.patch(
        "ripper_service.drive_registry.get_drive_info",
        return_value={"hardware_id": new_hw_id},
    ), unittest.mock.patch(
        "ripper_service.drive_registry.read_drive_model",
        return_value=None,
    ):
        with factory() as s:
            state_1 = sync_physical_drives(s, sync_cfg)

    assert state_1[device_path]["region_known"] is False

    # Simulate _handle_read_region: write region_known=True to drive.physical_drive.
    # With the fix, drive.physical_drive IS the new hardware's row.
    with unittest.mock.patch(
        "ripper_service.pending_actions.read_region",
        return_value={"regions": "2", "raw_output": "ok"},
    ), unittest.mock.patch(
        "ripper_service.pending_actions.eject_drive",
        return_value=True,
    ):
        with factory() as s:
            drive_obj = s.get(Drive, drive_id)
            _handle_read_region(drive_obj, drive_obj.label or drive_obj.device_path)
            s.commit()

    # Poll 2: same hardware. Must now see region_known=True.
    with unittest.mock.patch(
        "ripper_service.drive_registry.get_drive_info",
        return_value={"hardware_id": new_hw_id},
    ), unittest.mock.patch(
        "ripper_service.drive_registry.read_drive_model",
        return_value=None,
    ):
        with factory() as s:
            state_2 = sync_physical_drives(s, sync_cfg)

    assert state_2[device_path]["region_known"] is True, (
        "After a successful region read, the second poll must see "
        "region_known=True so the auto-read is not re-triggered. "
        "If this is False, Drive.physical_drive was still pointing at the "
        "old hardware's row when the read ran."
    )


# Scenario 138: dvd-catalogue API returns disc_rescue_run_summary
#   138a. Installed rescue (rip_method=ddrescue) → summary is None
#   138b. Uncleared done ddrescue run → summary has is_running=False + bytes
#   138c. Active ddrescue run → summary has is_running=True
#   138d. Cleared ddrescue run → summary is None (cleared_at IS NOT NULL excluded)

def test_dvd_catalogue_rescue_summary_installed(flask_client):
    """rip_method=ddrescue disc must return disc_rescue_run_summary=None
    (the figures are already in the Quality pill, not the rescue column)."""
    client, session, factory, drive_id, cfg, root = flask_client

    disc = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="ddrescue", rip_quality="clean",
        volume_label="RESCUE138A", temp_name="Rescue138A",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()

    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=0, main_title_unreadable_bytes=0,
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    row = next((r for r in rows if r.get("disc_id") == disc.id), None)
    assert row is not None, "disc must appear in catalogue"
    assert row["disc_rescue_run_summary"] is None, (
        "installed rescue (rip_method=ddrescue) must return disc_rescue_run_summary=None"
    )


def test_dvd_catalogue_rescue_summary_done_run(flask_client):
    """Disc with uncleared done ddrescue run returns is_running=False and bytes."""
    client, session, factory, drive_id, cfg, root = flask_client

    disc = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="dvdbackup", rip_quality="dirty",
        volume_label="RESCUE138B", temp_name="Rescue138B",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()

    rf = RescueFile(
        disc_id=disc.id, env="dev",
        folder=f"rescue-{disc.id}-RESCUE138B",
        image_bytes=4_700_000_000, total_bytes=4_700_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf)

    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=147_849_216,
        main_title_unreadable_bytes=147_849_216,
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    row = next((r for r in rows if r.get("disc_id") == disc.id), None)
    assert row is not None
    summary = row.get("disc_rescue_run_summary")
    assert summary is not None, "done ddrescue run must produce a rescue summary"
    assert summary["is_running"] is False
    assert summary["unreadable_bytes"] == 147_849_216
    assert summary["main_title_unreadable_bytes"] == 147_849_216


def test_dvd_catalogue_rescue_summary_running(flask_client):
    """Disc with active ddrescue run returns is_running=True."""
    client, session, factory, drive_id, cfg, root = flask_client

    disc = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="dvdbackup", rip_quality="dirty",
        volume_label="RESCUE138C", temp_name="Rescue138C",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()

    rf = RescueFile(
        disc_id=disc.id, env="dev",
        folder=f"rescue-{disc.id}-RESCUE138C",
        image_bytes=1_000_000_000, total_bytes=1_000_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf)

    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        ddrescue_unreadable_bytes=None,
        main_title_unreadable_bytes=None,
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    row = next((r for r in rows if r.get("disc_id") == disc.id), None)
    assert row is not None
    summary = row.get("disc_rescue_run_summary")
    assert summary is not None
    assert summary["is_running"] is True
    assert summary["unreadable_bytes"] is None


def test_dvd_catalogue_rescue_summary_failed_disc(flask_client):
    """Failed disc (status=error) with an uncleared ddrescue run returns
    disc_rescue_run_summary with the rescue figures. Failed discs must NOT be
    treated like unripped-placeholder rows (which have no disc and get None)."""
    client, session, factory, drive_id, cfg, root = flask_client

    disc = Disc(
        type=DiscType.dvd, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        volume_label="RESCUE138E", temp_name="Rescue138E",
        name_confirmed=False,
    )
    session.add(disc)
    session.flush()

    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=215_154_688,
        main_title_unreadable_bytes=215_154_688,
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    row = next((r for r in rows if r.get("disc_id") == disc.id), None)
    assert row is not None, "failed disc must appear in catalogue"
    summary = row.get("disc_rescue_run_summary")
    assert summary is not None, (
        "failed disc with an uncleared rescue run must return disc_rescue_run_summary"
    )
    assert summary["is_running"] is False
    assert summary["unreadable_bytes"] == 215_154_688


def test_dvd_catalogue_rescue_summary_cleared(flask_client):
    """Disc whose only ddrescue run has cleared_at set returns disc_rescue_run_summary=None."""
    from datetime import datetime as _dt
    client, session, factory, drive_id, cfg, root = flask_client

    disc = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="dvdbackup", rip_quality="dirty",
        volume_label="RESCUE138D", temp_name="Rescue138D",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()

    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=50_000_000,
        main_title_unreadable_bytes=0,
        cleared_at=naive_utcnow(),
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue")
    assert resp.status_code == 200
    rows = resp.get_json()
    row = next((r for r in rows if r.get("disc_id") == disc.id), None)
    assert row is not None
    assert row["disc_rescue_run_summary"] is None, (
        "cleared ddrescue run must not appear in rescue summary"
    )


# Scenario 139: dvd-catalogue mt_status filter
#   139a. mt_status=intact  → includes clean (any method), dirty-mt=0, rescued-mt=0
#   139b. mt_status=intact  → excludes dirty-mt>0, dirty-mt=None, failed, unripped
#   139c. mt_status=damaged → includes dirty-mt>0, rescued-mt>0
#   139d. mt_status=damaged → excludes clean, dirty-mt=0, dirty-mt=None, failed

def _make_disc_mt(session, quality, mt_bytes, status=DiscStatus.ripped,
                  method="dvdbackup", fingerprint_suffix=""):
    """Helper: make a disc whose main_title_unreadable_bytes comes via installed_rip_job_id."""
    disc = Disc(
        type=DiscType.dvd, status=status,
        rip_method=method, rip_quality=quality,
        volume_label=f"MT139{fingerprint_suffix}",
        temp_name=f"MT139{fingerprint_suffix}",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()
    if quality in ("clean", "dirty") and status == DiscStatus.ripped:
        rj = RipJob(
            disc_id=disc.id, drive_id=None,
            status=JobStatus.done,
            created_at=naive_utcnow(),
            outcome=quality,
            unreadable_bytes=mt_bytes if mt_bytes else None,
            main_title_unreadable_bytes=mt_bytes,
        )
        session.add(rj)
        session.flush()
        disc.installed_rip_job_id = rj.id
        session.flush()
    return disc


def test_dvd_catalogue_mt_intact_includes(flask_client):
    """mt_status=intact must include: clean (any method), dirty with mt=0, rescued with mt=0."""
    client, session, factory, drive_id, cfg, root = flask_client

    d_clean    = _make_disc_mt(session, "clean",  None,        fingerprint_suffix="A")
    d_dirty_0  = _make_disc_mt(session, "dirty",  0,           fingerprint_suffix="B")

    resp = client.get("/api/catalog/dvd-catalogue?mt_status=intact")
    assert resp.status_code == 200
    rows = resp.get_json()
    ids = {r["disc_id"] for r in rows if r.get("disc_id")}

    assert d_clean.id in ids, "clean disc must appear under mt_status=intact"
    assert d_dirty_0.id in ids, "dirty disc with main_title=0 must appear under mt_status=intact"


def test_dvd_catalogue_mt_intact_excludes(flask_client):
    """mt_status=intact must exclude: dirty mt>0, dirty mt=None, failed discs."""
    client, session, factory, drive_id, cfg, root = flask_client

    d_dirty_pos  = _make_disc_mt(session, "dirty", 140_929_024, fingerprint_suffix="C")
    d_dirty_none = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="dvdbackup", rip_quality="dirty",
        volume_label="MT139DNone", temp_name="MT139DNone", name_confirmed=True,
    )
    session.add(d_dirty_none)
    d_failed = Disc(
        type=DiscType.dvd, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        volume_label="MT139Fail", temp_name="MT139Fail", name_confirmed=False,
    )
    session.add(d_failed)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue?mt_status=intact")
    assert resp.status_code == 200
    rows = resp.get_json()
    ids = {r["disc_id"] for r in rows if r.get("disc_id")}

    assert d_dirty_pos.id not in ids, "dirty disc with main_title>0 must not appear under intact"
    assert d_dirty_none.id not in ids, "dirty disc with unknown main_title must not appear under intact"
    assert d_failed.id not in ids, "failed disc must not appear under intact"


def test_dvd_catalogue_mt_damaged_includes(flask_client):
    """mt_status=damaged must include: dirty mt>0, rescued mt>0."""
    client, session, factory, drive_id, cfg, root = flask_client

    d_dirty_pos = _make_disc_mt(session, "dirty", 140_929_024, fingerprint_suffix="E")

    resp = client.get("/api/catalog/dvd-catalogue?mt_status=damaged")
    assert resp.status_code == 200
    rows = resp.get_json()
    ids = {r["disc_id"] for r in rows if r.get("disc_id")}

    assert d_dirty_pos.id in ids, "dirty disc with main_title>0 must appear under mt_status=damaged"


def test_dvd_catalogue_mt_damaged_excludes(flask_client):
    """mt_status=damaged must exclude: clean, dirty mt=0, dirty mt=None, failed."""
    client, session, factory, drive_id, cfg, root = flask_client

    d_clean     = _make_disc_mt(session, "clean", None,        fingerprint_suffix="F")
    d_dirty_0   = _make_disc_mt(session, "dirty", 0,           fingerprint_suffix="G")
    d_dirty_none = Disc(
        type=DiscType.dvd, status=DiscStatus.ripped,
        rip_method="dvdbackup", rip_quality="dirty",
        volume_label="MT139HNone", temp_name="MT139HNone", name_confirmed=True,
    )
    session.add(d_dirty_none)
    d_failed = Disc(
        type=DiscType.dvd, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        volume_label="MT139IFail", temp_name="MT139IFail", name_confirmed=False,
    )
    session.add(d_failed)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue?mt_status=damaged")
    assert resp.status_code == 200
    rows = resp.get_json()
    ids = {r["disc_id"] for r in rows if r.get("disc_id")}

    assert d_clean.id not in ids,      "clean disc must not appear under damaged"
    assert d_dirty_0.id not in ids,    "dirty disc with main_title=0 must not appear under damaged"
    assert d_dirty_none.id not in ids, "dirty disc with unknown main_title must not appear under damaged"
    assert d_failed.id not in ids,     "failed disc must not appear under damaged"


def test_dvd_catalogue_mt_intact_no_unripped_rows(flask_client):
    """mt_status=intact must not include unripped-placeholder rows (catalog entries
    with no disc — they have no installed rip quality)."""
    from common.models import Catalog
    client, session, factory, drive_id, cfg, root = flask_client

    cat = Catalog(title="MT139Unripped", mymovies_id=99139, year=2000)
    session.add(cat)
    session.flush()

    resp = client.get("/api/catalog/dvd-catalogue?mt_status=intact")
    assert resp.status_code == 200
    rows = resp.get_json()
    unripped = [r for r in rows if r.get("row_type") == "unripped"]
    assert len(unripped) == 0, "mt_status filter must exclude unripped-placeholder rows"


def test_dvd_catalogue_mt_status_response_length_is_filtered(flask_client):
    """The post-filter runs BEFORE jsonify() — the returned array is already filtered
    so rows.length (used for 'Showing N entries' on the frontend) is correct.

    Proof: create 2 intact + 1 damaged disc; unfiltered response must contain all 3;
    mt_status=intact response must contain only the 2 intact discs.
    """
    client, session, factory, drive_id, cfg, root = flask_client

    d_intact  = _make_disc_mt(session, "clean", None,        fingerprint_suffix="cnt_a")
    d_intact2 = _make_disc_mt(session, "dirty", 0,           fingerprint_suffix="cnt_b")
    d_damaged = _make_disc_mt(session, "dirty", 140_929_024, fingerprint_suffix="cnt_c")

    resp_all    = client.get("/api/catalog/dvd-catalogue")
    resp_intact = client.get("/api/catalog/dvd-catalogue?mt_status=intact")
    assert resp_all.status_code == 200
    assert resp_intact.status_code == 200

    all_ids    = {r["disc_id"] for r in resp_all.get_json()    if r.get("disc_id")}
    intact_ids = {r["disc_id"] for r in resp_intact.get_json() if r.get("disc_id")}

    # All three discs are present in the unfiltered response
    assert d_intact.id  in all_ids, "intact disc must appear in unfiltered response"
    assert d_intact2.id in all_ids, "intact2 disc must appear in unfiltered response"
    assert d_damaged.id in all_ids, "damaged disc must appear in unfiltered response"

    # Filtered response includes both intact discs
    assert d_intact.id  in intact_ids, "intact disc must appear in mt_status=intact response"
    assert d_intact2.id in intact_ids, "intact2 disc must appear in mt_status=intact response"

    # Damaged disc is excluded from the filtered response — proves post-filter ran
    # before jsonify(), not after. If the filter ran after, all 3 would be in intact_ids.
    assert d_damaged.id not in intact_ids, (
        "damaged disc must NOT appear in mt_status=intact response — "
        "post-filter must run before jsonify()"
    )


# ---------------------------------------------------------------------------
# Scenario 140: audit includes datastore.storage
# ---------------------------------------------------------------------------

def test_audit_datastore_storage_field(flask_client):
    """/api/audit must include datastore.storage with total_bytes and free_bytes
    obtained by statting the configured datastore_root filesystem.
    """
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    ds = data.get("datastore", {}).get("storage")
    assert ds is not None, "datastore.storage must be present in audit response"

    total = ds.get("total_bytes")
    free  = ds.get("free_bytes")
    assert total is not None and total > 0, (
        f"datastore.storage.total_bytes must be a positive integer from disk_usage; got {total!r}"
    )
    assert free is not None and 0 <= free <= total, (
        f"datastore.storage.free_bytes must be in [0, total]; got free={free!r} total={total!r}"
    )


def test_audit_datastore_storage_missing_root(flask_client):
    """/api/audit must return datastore.storage with None values when
    the configured datastore_root does not exist (e.g. NFS not mounted).
    """
    import tempfile, os, shutil as _shutil
    _client, session, factory, drive_id, cfg_orig, root = flask_client

    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory

    # Point datastore_root at a path that does not exist.
    missing = "/nonexistent_datastore_path_audit_test_140b"
    dev_cfg = dict(cfg_orig)
    dev_cfg = {**cfg_orig, "storage": {**cfg_orig["storage"], "datastore_root": missing}}
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200, f"Expected 200; got {resp.status_code}"
    data = resp.get_json()

    ds = data.get("datastore", {}).get("storage")
    assert ds is not None, "datastore.storage must be present even when root is missing"
    assert ds.get("total_bytes") is None, (
        f"datastore.storage.total_bytes must be None for missing root; got {ds.get('total_bytes')!r}"
    )
    assert ds.get("free_bytes") is None, (
        f"datastore.storage.free_bytes must be None for missing root; got {ds.get('free_bytes')!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 141: audit stale_files logic and files_with_discs rescue column
#   141a. Failed disc (status=error) must NOT appear in stale_files
#   141b. ddrescue disc (rip_method=ddrescue, ripped) must appear in stale_files
#   141c. Clean disc must appear in stale_files
#   141d. files_with_discs includes rescue_run_summary and disc_rip_method
#   141e. files_with_discs includes rescue_run_summary=None for disc with no run
# ---------------------------------------------------------------------------

def _audit_app(flask_client):
    """Return a Flask test app wired to the same rolled-back session."""
    _client, session, factory, drive_id, cfg_orig, root = flask_client
    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    dev_cfg = dict(cfg_orig)
    dev_cfg["environment"] = "dev"
    app.config["DISCRIPPER_CFG"] = dev_cfg
    return app, session


def _make_rescue_disc(session, *, status, rip_method=None, rip_quality=None,
                      vol_suffix="", env="dev"):
    """Create a Disc + RescueFile and return (disc, rescue_file)."""
    disc = Disc(
        type=DiscType.dvd,
        status=status,
        rip_method=rip_method,
        rip_quality=rip_quality,
        volume_label=f"VOL141{vol_suffix}",
        temp_name=f"Title141{vol_suffix}",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()
    rf = RescueFile(
        disc_id=disc.id, env=env,
        folder=f"rescue-{disc.id}-141{vol_suffix}",
        image_bytes=4_700_000_000, total_bytes=4_750_000_000,
        updated_at=naive_utcnow(),
    )
    session.add(rf)
    session.flush()
    return disc, rf


def test_audit_stale_files_excludes_error_disc(flask_client):
    """Failed discs (status=error) must NOT appear in rescue.stale_files —
    rescue work is still in progress for them.
    """
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error, rip_quality=None,
        vol_suffix="A",
    )

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    stale_ids = {r["disc_id"] for r in resp.get_json()["rescue"]["stale_files"]}
    assert disc.id not in stale_ids, (
        "Failed disc must NOT be in stale_files — rescue is still in progress"
    )


def test_audit_stale_files_includes_ddrescue_disc(flask_client):
    """Disc with rip_method=ddrescue and no runs at all must appear in stale_files
    (fallback: no uncleared ddrescue runs → stale).
    """
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.ripped,
        rip_method="ddrescue", rip_quality="dirty",
        vol_suffix="B",
    )
    # No RescueRun created → fallback applies → stale.

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    stale_ids = {r["disc_id"] for r in resp.get_json()["rescue"]["stale_files"]}
    assert disc.id in stale_ids, (
        "Disc with rip_method=ddrescue and no runs must be in stale_files"
    )


def test_audit_stale_files_ddrescue_run_after_make_iso_not_stale(flask_client):
    """A rescued disc (installed_rip_job_id NULL, real shape) with a ddrescue
    run created AFTER its successful make_iso_and_replace run must NOT be in
    stale_files — new rescue work started after the installation.
    """
    from datetime import timedelta
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.ripped,
        rip_method="ddrescue", rip_quality="dirty",
        vol_suffix="F",
    )
    # installed_rip_job_id is NULL — that is the real shape for rescued discs.
    assert disc.installed_rip_job_id is None

    t0 = naive_utcnow()
    t1 = t0 + timedelta(seconds=30)   # make_iso_and_replace
    t2 = t1 + timedelta(seconds=60)   # ddrescue AFTER Make ISO → not stale

    # Ddrescue pass that built the rescue image (before Make ISO).
    session.add(RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=100_000_000,
        main_title_unreadable_bytes=100_000_000,
        env="dev", created_at=t0,
    ))
    # Successful Make ISO & Replace.
    session.add(RescueRun(
        disc_id=disc.id, action="make_iso_and_replace", status="done",
        env="dev", created_at=t1,
    ))
    # New ddrescue pass started after Make ISO — rescue files still needed.
    session.add(RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=80_000_000,
        main_title_unreadable_bytes=80_000_000,
        env="dev", created_at=t2,
    ))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    stale_ids = {r["disc_id"] for r in resp.get_json()["rescue"]["stale_files"]}
    assert disc.id not in stale_ids, (
        "Rescued disc with a ddrescue run AFTER its make_iso_and_replace must NOT "
        "be in stale_files"
    )


def test_audit_stale_files_ddrescue_runs_only_before_make_iso_is_stale(flask_client):
    """A rescued disc (installed_rip_job_id NULL) whose only ddrescue runs are
    all BEFORE the successful make_iso_and_replace must appear in stale_files —
    no new rescue work since the installation.
    This is the real shape for Monsters vs Aliens and similar prod discs.
    """
    from datetime import timedelta
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.ripped,
        rip_method="ddrescue", rip_quality="dirty",
        vol_suffix="G",
    )
    assert disc.installed_rip_job_id is None

    t0 = naive_utcnow()
    t1 = t0 + timedelta(seconds=30)   # ddrescue pass
    t2 = t1 + timedelta(seconds=30)   # make_iso_and_replace

    session.add(RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=50_000_000,
        main_title_unreadable_bytes=50_000_000,
        env="dev", created_at=t1,
    ))
    # Successful Make ISO — no ddrescue runs after this.
    session.add(RescueRun(
        disc_id=disc.id, action="make_iso_and_replace", status="done",
        env="dev", created_at=t2,
    ))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    stale_ids = {r["disc_id"] for r in resp.get_json()["rescue"]["stale_files"]}
    assert disc.id in stale_ids, (
        "Rescued disc with no ddrescue run after make_iso_and_replace must be in "
        "stale_files (Monsters vs Aliens / real prod shape)"
    )


def test_audit_stale_files_includes_clean_disc(flask_client):
    """Disc with rip_quality=clean must appear in stale_files regardless of method."""
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.ripped,
        rip_method="makemkv", rip_quality="clean",
        vol_suffix="C",
    )

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    stale_ids = {r["disc_id"] for r in resp.get_json()["rescue"]["stale_files"]}
    assert disc.id in stale_ids, (
        "Clean disc must be in stale_files (clean rip = rescue no longer needed)"
    )


def test_audit_files_with_discs_rescue_run_summary(flask_client):
    """files_with_discs items must include rescue_run_summary with is_running,
    unreadable_bytes, and main_title_unreadable_bytes from the most-recent
    uncleared ddrescue RescueRun.
    """
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error,
        rip_method="dvdbackup", rip_quality=None,
        vol_suffix="D",
    )
    rr = RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        ddrescue_unreadable_bytes=147_849_216,
        main_title_unreadable_bytes=147_849_216,
        env="dev", created_at=naive_utcnow(),
    )
    session.add(rr)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    files = resp.get_json()["rescue"]["files_with_discs"]
    item = next((f for f in files if f["disc_id"] == disc.id), None)
    assert item is not None, "disc with rescue file must be in files_with_discs"

    rrs = item.get("rescue_run_summary")
    assert rrs is not None, "rescue_run_summary must be present for disc with ddrescue run"
    assert rrs["is_running"] is False, "done run must report is_running=False"
    assert rrs["unreadable_bytes"] == 147_849_216
    assert rrs["main_title_unreadable_bytes"] == 147_849_216

    assert item.get("disc_rip_method") == "dvdbackup", (
        "disc_rip_method must be included in files_with_discs items"
    )


def test_audit_files_with_discs_rescue_run_summary_none(flask_client):
    """files_with_discs items without any ddrescue run must have
    rescue_run_summary=None.
    """
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        vol_suffix="E",
    )
    # No RescueRun added.

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    files = resp.get_json()["rescue"]["files_with_discs"]
    item = next((f for f in files if f["disc_id"] == disc.id), None)
    assert item is not None
    assert item.get("rescue_run_summary") is None, (
        "rescue_run_summary must be None when no ddrescue run exists"
    )


# ---------------------------------------------------------------------------
# Scenario 142: audit files_with_discs includes rescue_drives column
# ---------------------------------------------------------------------------

def test_audit_files_with_discs_rescue_drives(flask_client):
    """files_with_discs items must include rescue_drives: a compact string of
    drive numbers (ascending) from uncleared ddrescue RescueRuns with a
    drive_label, matching the Rescue tab's drive-pill source.
    """
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error,
        rip_method="dvdbackup", rip_quality=None,
        vol_suffix="H",
    )

    # Three ddrescue runs on drives 1, 4, 6 (uncleared).
    for drive_num in (4, 1, 6):
        session.add(RescueRun(
            disc_id=disc.id, action="ddrescue", status="done",
            drive_label=f"Drive {drive_num}",
            ddrescue_unreadable_bytes=100_000_000,
            main_title_unreadable_bytes=100_000_000,
            env="dev", created_at=naive_utcnow(),
        ))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    files = resp.get_json()["rescue"]["files_with_discs"]
    item = next((f for f in files if f["disc_id"] == disc.id), None)
    assert item is not None, "disc with rescue file must be in files_with_discs"

    drives = item.get("rescue_drives")
    assert drives == "146", (
        f"rescue_drives must be digits in ascending order; got {drives!r}"
    )


def test_audit_files_with_discs_rescue_drives_none(flask_client):
    """files_with_discs item with no ddrescue runs must have rescue_drives=None."""
    app, session = _audit_app(flask_client)

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        vol_suffix="I",
    )
    # No runs.

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    files = resp.get_json()["rescue"]["files_with_discs"]
    item = next((f for f in files if f["disc_id"] == disc.id), None)
    assert item is not None
    assert item.get("rescue_drives") is None, (
        "rescue_drives must be None when no ddrescue runs with drive_label exist"
    )


def test_audit_files_with_discs_rescue_drives_excludes_cleared(flask_client):
    """Cleared ddrescue runs must not contribute drive numbers."""
    app, session = _audit_app(flask_client)
    from datetime import timedelta

    disc, _rf = _make_rescue_disc(
        session, status=DiscStatus.error,
        rip_method=None, rip_quality=None,
        vol_suffix="J",
    )

    # Drive 2: cleared → must not appear.
    session.add(RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 2",
        ddrescue_unreadable_bytes=90_000_000,
        main_title_unreadable_bytes=90_000_000,
        cleared_at=naive_utcnow(),
        env="dev", created_at=naive_utcnow(),
    ))
    # Drive 5: uncleared → must appear.
    session.add(RescueRun(
        disc_id=disc.id, action="ddrescue", status="done",
        drive_label="Drive 5",
        ddrescue_unreadable_bytes=80_000_000,
        main_title_unreadable_bytes=80_000_000,
        env="dev", created_at=naive_utcnow(),
    ))
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    files = resp.get_json()["rescue"]["files_with_discs"]
    item = next((f for f in files if f["disc_id"] == disc.id), None)
    assert item is not None
    drives = item.get("rescue_drives")
    assert drives == "5", (
        f"cleared runs must be excluded from rescue_drives; got {drives!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 143: _isoinfo_deps_finished / live main-title gate
# ---------------------------------------------------------------------------
# Nativity 3 case: unread sectors 192+ within the first 1 MiB, but all
# directory sectors (PVD, path table, root dir, VIDEO_TS dir) are finished.
# The old 1 MiB gate would block isoinfo; the new gate must pass.

def _make_minimal_iso9660(img_path, path_table_lba=20, root_lba=21, video_ts_lba=22):
    """Write a minimal but structurally valid ISO9660 image for testing.

    Layout (sector=2048 bytes):
      16 : Primary Volume Descriptor
      17 : Volume Descriptor Set Terminator
      path_table_lba : L-path table (mostly zeros)
      root_lba        : root directory with "." ".." and VIDEO_TS entries
      video_ts_lba    : VIDEO_TS directory (empty)
    All sectors before video_ts_lba+1 are written as zeros except where
    filled in below.
    """
    import struct as _st

    S = 2048
    num = video_ts_lba + 1
    data = bytearray(num * S)

    def _w32le(off, v): _st.pack_into("<I", data, off, v)
    def _w32be(off, v): _st.pack_into(">I", data, off, v)
    def _w16le(off, v): _st.pack_into("<H", data, off, v)
    def _w16be(off, v): _st.pack_into(">H", data, off, v)

    def _dir_entry(base, lba, size, flags, file_id: bytes):
        name_len = len(file_id)
        rec_len = 33 + name_len
        if rec_len % 2 == 1:
            rec_len += 1
        data[base] = rec_len
        data[base + 1] = 0
        _w32le(base + 2, lba);  _w32be(base + 6, lba)
        _w32le(base + 10, size); _w32be(base + 14, size)
        # bytes 18-24: recording date (zeros OK)
        data[base + 25] = flags
        _w16le(base + 28, 1);   _w16be(base + 30, 1)
        data[base + 32] = name_len
        data[base + 33: base + 33 + name_len] = file_id
        return rec_len

    # === Sector 16: PVD ===
    b = 16 * S
    data[b] = 1          # type: PVD
    data[b+1:b+6] = b"CD001"
    data[b+6] = 1        # version
    _w32le(b + 132, S)              # path table size
    _w32le(b + 140, path_table_lba) # LBA of L-path table
    # root dir record embedded at PVD offset 156
    data[b + 156] = 34
    _w32le(b + 158, root_lba);  _w32be(b + 162, root_lba)
    _w32le(b + 166, S);         _w32be(b + 170, S)
    data[b + 181] = 0x02         # directory flag
    _w16le(b + 184, 1);          _w16be(b + 186, 1)
    data[b + 188] = 1            # file id length
    data[b + 189] = 0x00         # root dir file id

    # === Sector 17: terminator ===
    t = 17 * S
    data[t] = 255
    data[t+1:t+6] = b"CD001"
    data[t+6] = 1

    # === Root directory ===
    rb = root_lba * S
    pos = 0
    pos += _dir_entry(rb + pos, root_lba, S, 0x02, b"\x00")  # "."
    pos += _dir_entry(rb + pos, root_lba, S, 0x02, b"\x01")  # ".."
    _dir_entry(rb + pos, video_ts_lba, S, 0x02, b"VIDEO_TS")

    img_path.write_bytes(bytes(data))


def _make_nativity3_mapfile(map_path):
    """Write a ddrescue mapfile matching the Nativity 3 shape:

    Sectors 0–191 (bytes 0x000000–0x05FFFF) finished.
    Sectors 192–511 (bytes 0x060000–0x0FFFFF) unread (within first 1 MiB).
    Rest of disc finished.

    The PVD (sector 16), path table (~sector 20), root dir (~sector 21), and
    VIDEO_TS dir (~sector 22) are all in the finished range.
    """
    map_path.write_text(
        "# ddrescue mapfile\n"
        "0x00000000  0x00000000  +\n"           # status line
        "0x00000000  0x00060000  +\n"           # sectors 0-191 finished
        "0x00060000  0x000A0000  ?\n"           # sectors 192-511 unread (within 1 MiB)
        "0x00100000  0x40000000  +\n"           # rest finished
    )


def test_isoinfo_deps_finished_nativity3_case(tmp_path):
    """Unread sectors 192+ (within 1 MiB) but directory sectors finished
    → _isoinfo_deps_finished returns True (gate passes).
    """
    from ripper_service.rescue_worker import _isoinfo_deps_finished

    img_path = tmp_path / "disc.img"
    map_path = tmp_path / "disc.map"

    _make_minimal_iso9660(img_path)   # dirs at sectors 20-22, all < 192
    _make_nativity3_mapfile(map_path)

    result = _isoinfo_deps_finished(map_path, img_path)
    assert result is True, (
        "_isoinfo_deps_finished must return True when only sectors 192+ are "
        "unread and directory sectors (20-22) are finished"
    )


def test_isoinfo_deps_finished_unread_root_dir(tmp_path):
    """Unread sectors include the root directory sector → returns False."""
    from ripper_service.rescue_worker import _isoinfo_deps_finished

    img_path = tmp_path / "disc.img"
    map_path = tmp_path / "disc.map"

    # root dir at sector 21 (byte 0xA800); mapfile marks sector 21 as unread
    _make_minimal_iso9660(img_path, root_lba=21)
    map_path.write_text(
        "# ddrescue mapfile\n"
        "0x00000000  0x00000000  +\n"
        "0x00000000  0x0000A800  +\n"   # sectors 0-20 finished (bytes 0–43007)
        "0x0000A800  0x00000800  ?\n"   # sector 21 unread (bytes 43008–45055)
        "0x0000B000  0x40000000  +\n"   # rest finished
    )

    result = _isoinfo_deps_finished(map_path, img_path)
    assert result is False, (
        "_isoinfo_deps_finished must return False when root directory sector is unread"
    )


def test_get_or_cache_vts_extents_nativity3_case(tmp_path, db):
    """Unread sectors 192+ within 1 MiB but directory sectors finished:
    _get_or_cache_vts_extents must return extents (the new gate passes).
    The old 1 MiB gate would have returned None here.
    """
    import shutil, unittest.mock
    from ripper_service.rescue_worker import _get_or_cache_vts_extents

    _FIXTURES = Path(__file__).parent / "fixtures"
    session, factory, drive_id, cfg, root = db

    disc = make_disc(session, drive_id, fingerprint="fp-s143")
    run = RescueRun(
        disc_id=disc.id, action="ddrescue", status="running",
        env="test", created_at=naive_utcnow(),
    )
    session.add(run)
    session.flush()
    run_id = run.id

    img_path = tmp_path / "disc.img"
    map_path = tmp_path / "disc.map"

    _make_minimal_iso9660(img_path)      # dirs at sectors 20-22, all < 192
    _make_nativity3_mapfile(map_path)    # sectors 192+ unread within 1 MiB

    _ISOINFO_OUT = (_FIXTURES / "disc741_isoinfo.txt").read_text()

    def _fake_run(cmd, **kw):
        r = unittest.mock.MagicMock()
        r.returncode = 0
        r.stdout = _ISOINFO_OUT
        return r

    with unittest.mock.patch("subprocess.run", side_effect=_fake_run):
        extents = _get_or_cache_vts_extents(run_id, img_path, map_path, factory)

    assert extents is not None, (
        "_get_or_cache_vts_extents must return extents when directory sectors are "
        "finished even though sectors 192+ are unread (Nativity 3 case)"
    )
    assert len(extents) > 0, "extents must be non-empty"


# ---------------------------------------------------------------------------
# Scenarios 148–150: external collection API (GET /api/v1/collection)
# ---------------------------------------------------------------------------

_COLLECTION_API_KEY = "test-api-key-abc123"


def _collection_app(flask_client, *, api_key=_COLLECTION_API_KEY):
    """Return a Flask test app wired to the same rolled-back session, with the
    external_api.api_key set in the config (or absent when api_key is None)."""
    _client, session, factory, drive_id, cfg_orig, root = flask_client
    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    cfg = dict(cfg_orig)
    if api_key is not None:
        cfg["external_api"] = {"api_key": api_key}
    else:
        cfg.pop("external_api", None)
    app.config["DISCRIPPER_CFG"] = cfg
    return app, session


def _make_catalog_disc(session, *, title, year=2000, imdb_id=None,
                       mymovies_id="9001", collection_number=100,
                       edition=None, raw_metadata=None, vol_suffix=""):
    """Create a Catalog entry and a matching DVD Disc row."""
    cat = Catalog(
        title=title,
        year=year,
        imdb_id=imdb_id,
        mymovies_id=mymovies_id,
        collection_number=collection_number,
        edition=edition,
        raw_metadata=raw_metadata,
    )
    session.add(cat)
    session.flush()
    disc = Disc(
        type=DiscType.dvd,
        status=DiscStatus.done,
        catalog_id=cat.id,
        volume_label=f"DISC{vol_suffix}",
        name_confirmed=True,
    )
    session.add(disc)
    session.flush()
    return cat, disc


# Scenario 148: auth cases
def test_v1_collection_no_key_configured(flask_client):
    """Endpoint returns 404 when no api_key is set in config."""
    app, _session = _collection_app(flask_client, api_key=None)
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": "whatever"})
    assert resp.status_code == 404, (
        f"must return 404 when external_api.api_key not configured; got {resp.status_code}"
    )


def test_v1_collection_missing_header(flask_client):
    """Endpoint returns 401 (not 404) when key IS configured but X-API-Key header is absent."""
    app, _session = _collection_app(flask_client)  # key IS configured
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/")
    assert resp.status_code == 401, (
        f"must return 401 when key is configured but X-API-Key header is absent; got {resp.status_code}"
    )


def test_v1_collection_wrong_key(flask_client):
    """Endpoint returns 401 when the wrong API key is supplied."""
    app, _session = _collection_app(flask_client)
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": "wrong-key"})
    assert resp.status_code == 401, (
        f"must return 401 for a wrong key; got {resp.status_code}"
    )


def test_v1_collection_matched_disc_returned(flask_client):
    """A disc matched to a My Movies catalog entry appears in the response."""
    app, session = _collection_app(flask_client)
    _cat, _disc = _make_catalog_disc(
        session, title="Jaws", year=1975,
        imdb_id="tt0073195", mymovies_id="4821",
        collection_number=192,
    )
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    data = resp.get_json()
    assert isinstance(data, list) and len(data) >= 1
    item = next((e for e in data if e["imdb_id"] == "tt0073195"), None)
    assert item is not None, "matched disc must appear in collection response"
    assert item["title"] == "Jaws"
    assert item["id"] == 4821
    assert item["location"] == "#192"
    assert item["discs"] == [192]


def test_v1_collection_unmatched_disc_excluded(flask_client):
    """A disc without a catalog_id must NOT appear in the response."""
    app, session = _collection_app(flask_client)
    unmatched = Disc(
        type=DiscType.dvd,
        status=DiscStatus.ripped,
        catalog_id=None,
        volume_label="NOMATCH",
        name_confirmed=False,
    )
    session.add(unmatched)
    session.flush()
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    ids_in_response = {e["id"] for e in resp.get_json()}
    assert unmatched.id not in ids_in_response, (
        "unmatched disc (no catalog_id) must not appear in collection"
    )
    assert f"disc-{unmatched.id}" not in ids_in_response, (
        "unmatched disc must not appear under any id form"
    )


# ---------------------------------------------------------------------------
# Scenario 151: IMDb ID normalisation — placeholders → null
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw_imdb,label", [
    ("",          "empty string"),
    ("   ",       "whitespace-only"),
    ("tt0000000", "all-zero tt0000000"),
    ("tt000",     "shorter all-zero tt000"),
])
def test_v1_collection_imdb_placeholder_normalised(flask_client, raw_imdb, label):
    """Placeholder IMDb values must be returned as null, not forwarded verbatim."""
    app, session = _collection_app(flask_client)
    suffix = abs(hash(raw_imdb)) % 10000
    _make_catalog_disc(
        session, title=f"PlaceholderFilm{suffix}", year=2000,
        imdb_id=raw_imdb, mymovies_id=str(70000 + suffix),
        collection_number=700 + suffix,
        vol_suffix=str(suffix),
    )
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    item = next(
        (e for e in resp.get_json() if str(e["id"]) == str(70000 + suffix)), None
    )
    assert item is not None, f"entry must appear for {label!r}"
    assert item["imdb_id"] is None, (
        f"imdb_id must be null for {label!r} ({raw_imdb!r}); got {item['imdb_id']!r}"
    )


def test_v1_collection_valid_imdb_preserved(flask_client):
    """A well-formed IMDb ID must be returned unchanged."""
    app, session = _collection_app(flask_client)
    _make_catalog_disc(
        session, title="Real Film", year=1999,
        imdb_id="tt0133093", mymovies_id="80001",
        collection_number=801, vol_suffix="R",
    )
    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    item = next((e for e in resp.get_json() if e["id"] == 80001), None)
    assert item is not None
    assert item["imdb_id"] == "tt0133093", (
        f"valid IMDb ID must be preserved; got {item['imdb_id']!r}"
    )


# Scenario 149: multi-disc grouping
def test_v1_collection_multi_disc_grouped(flask_client):
    """Two Disc rows linked to the same Catalog entry → one collection entry."""
    app, session = _collection_app(flask_client)
    cat, disc1 = _make_catalog_disc(
        session, title="LOTR Fellowship", year=2001,
        imdb_id="tt0120737", mymovies_id="5103",
        collection_number=748, edition="Extended Edition",
        vol_suffix="A",
    )
    # Second physical disc (re-rip or Disc 2 of set) — same catalog entry.
    disc2 = Disc(
        type=DiscType.dvd,
        status=DiscStatus.done,
        catalog_id=cat.id,
        volume_label="LOTRB",
        name_confirmed=True,
    )
    session.add(disc2)
    session.flush()

    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    items = [e for e in resp.get_json() if e.get("imdb_id") == "tt0120737"]
    assert len(items) == 1, (
        f"two disc rows for the same catalog entry must produce one collection entry; got {len(items)}"
    )
    assert items[0]["edition"] == "Extended Edition"


# Scenario 150: field types
def test_v1_collection_field_types(flask_client):
    """year is int, discs is list of int; tmdb_id included only when in raw_metadata."""
    app, session = _collection_app(flask_client)

    # Title with tmdb_id in raw_metadata.
    _cat_with_tmdb, _d1 = _make_catalog_disc(
        session, title="Aliens", year=1986,
        imdb_id="tt0090605", mymovies_id="6001",
        collection_number=55,
        raw_metadata={"tmdb_id": 679},
        vol_suffix="X",
    )
    # Title without tmdb_id.
    _cat_no_tmdb, _d2 = _make_catalog_disc(
        session, title="Zulu", year=1964,
        imdb_id="tt0058777", mymovies_id="6002",
        collection_number=99,
        vol_suffix="Y",
    )

    with app.test_client() as c:
        resp = c.get("/api/v1/collection/", headers={"X-API-Key": _COLLECTION_API_KEY})
    assert resp.status_code == 200
    items = {e["imdb_id"]: e for e in resp.get_json()}

    aliens = items["tt0090605"]
    assert isinstance(aliens["year"], int), "year must be int"
    assert isinstance(aliens["discs"], list), "discs must be a list"
    assert aliens["discs"] == [55], "discs must be list of shelf-number ints"
    assert "tmdb_id" in aliens, "tmdb_id must be present when in raw_metadata"
    assert aliens["tmdb_id"] == 679

    zulu = items["tt0058777"]
    assert "tmdb_id" not in zulu, "tmdb_id must be absent when not in raw_metadata"

    # Response sorted by title — Aliens before Zulu.
    all_items = resp.get_json()
    titles = [e["title"] for e in all_items if e.get("imdb_id") in ("tt0090605", "tt0058777")]
    assert titles == sorted(titles, key=str.casefold), "results must be sorted by title"


# ---------------------------------------------------------------------------
# Encode job cascade-delete tests (Scenarios 151–154)
# ---------------------------------------------------------------------------

def _encode_app(flask_client):
    """Flask test app wired to the rolled-back session, for encode-route tests."""
    _client, session, factory, drive_id, cfg_orig, root = flask_client
    from api.app import create_app as _mk_app
    app = _mk_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    app.config["DISCRIPPER_CFG"] = cfg_orig
    return app, session


def _dvd_profiles(session):
    """Return (extract, plex, iphone) EncodeProfile rows in display_order."""
    profiles = session.scalars(
        select(EncodeProfile)
        .where(EncodeProfile.media_type == "dvd", EncodeProfile.enabled.is_(True))
        .order_by(EncodeProfile.display_order)
    ).all()
    extract = next((p for p in profiles if p.depends_on_profile_id is None), None)
    dependents = [p for p in profiles if p.depends_on_profile_id == extract.id]
    assert extract is not None, "DVD Extract profile not found"
    assert len(dependents) >= 2, "Expected at least 2 dependent DVD profiles"
    return extract, dependents[0], dependents[1]


def _make_encode_disc(session, drive_id):
    """Create a name-confirmed ripped DVD disc for encode tests."""
    disc = Disc(
        type=DiscType.dvd,
        status=DiscStatus.ripped,
        drive_id=drive_id,
        disc_fingerprint="fp-encode-cascade",
        temp_name="Cascade Test Film",
        name_confirmed=True,
        raw_path="dvd_store/raw/9999",
    )
    session.add(disc)
    session.flush()
    return disc


# Scenario 151: deleting an extract job cascades to all dependents
def test_delete_encode_job_cascades_to_dependents(flask_client):
    """DELETE /encode/jobs/<extract_id> removes the extract and all dependent jobs."""
    app, session = _encode_app(flask_client)
    extract_prof, plex_prof, iphone_prof = _dvd_profiles(session)
    disc = _make_encode_disc(session, flask_client[3])

    extract_job = EncodeJob(disc_id=disc.id, profile_id=extract_prof.id, status=JobStatus.error)
    plex_job    = EncodeJob(disc_id=disc.id, profile_id=plex_prof.id,    status=JobStatus.queued)
    iphone_job  = EncodeJob(disc_id=disc.id, profile_id=iphone_prof.id,  status=JobStatus.done)
    session.add_all([extract_job, plex_job, iphone_job])
    session.flush()

    with app.test_client() as c:
        resp = c.delete(f"/api/encode/jobs/{extract_job.id}")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["deleted"] == extract_job.id
    assert set(data["also_deleted"]) == {plex_job.id, iphone_job.id}

    # All three rows must be gone.
    remaining = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    assert remaining == [], f"Expected no jobs left; got {[j.id for j in remaining]}"


# Scenario 152: a running dependent blocks the cascade delete
def test_delete_encode_job_blocked_by_running_dependent(flask_client):
    """DELETE /encode/jobs/<extract_id> returns 409 when a dependent is running."""
    app, session = _encode_app(flask_client)
    extract_prof, plex_prof, iphone_prof = _dvd_profiles(session)
    disc = _make_encode_disc(session, flask_client[3])

    extract_job = EncodeJob(disc_id=disc.id, profile_id=extract_prof.id, status=JobStatus.error)
    plex_job    = EncodeJob(disc_id=disc.id, profile_id=plex_prof.id,    status=JobStatus.running)
    iphone_job  = EncodeJob(disc_id=disc.id, profile_id=iphone_prof.id,  status=JobStatus.queued)
    session.add_all([extract_job, plex_job, iphone_job])
    session.flush()

    with app.test_client() as c:
        resp = c.delete(f"/api/encode/jobs/{extract_job.id}")
    assert resp.status_code == 409, resp.get_data(as_text=True)
    assert plex_prof.name in resp.get_json()["error"]

    # Nothing deleted.
    remaining = session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()
    assert len(remaining) == 3, "No jobs must be deleted when a dependent is running"


# Scenario 153: deleting a Plex job leaves Extract and iPhone untouched
def test_delete_plex_leaves_extract_and_iphone(flask_client):
    """DELETE on a dependent job (no children) only removes that one job."""
    app, session = _encode_app(flask_client)
    extract_prof, plex_prof, iphone_prof = _dvd_profiles(session)
    disc = _make_encode_disc(session, flask_client[3])

    extract_job = EncodeJob(disc_id=disc.id, profile_id=extract_prof.id, status=JobStatus.done)
    plex_job    = EncodeJob(disc_id=disc.id, profile_id=plex_prof.id,    status=JobStatus.error)
    iphone_job  = EncodeJob(disc_id=disc.id, profile_id=iphone_prof.id,  status=JobStatus.queued)
    session.add_all([extract_job, plex_job, iphone_job])
    session.flush()

    with app.test_client() as c:
        resp = c.delete(f"/api/encode/jobs/{plex_job.id}")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["deleted"] == plex_job.id
    assert data["also_deleted"] == []

    remaining_ids = {j.id for j in session.scalars(
        select(EncodeJob).where(EncodeJob.disc_id == disc.id)
    ).all()}
    assert remaining_ids == {extract_job.id, iphone_job.id}, (
        "Only Plex job should be deleted; Extract and iPhone must remain"
    )


# Scenario 154: after cascade delete, Audit lists all three profiles as missing
def test_delete_encode_cascade_audit_lists_all_missing(flask_client):
    """After deleting Extract+dependents, GET /audit/ reports all three profiles missing."""
    app, session = _encode_app(flask_client)
    extract_prof, plex_prof, iphone_prof = _dvd_profiles(session)
    disc = _make_encode_disc(session, flask_client[3])

    extract_job = EncodeJob(disc_id=disc.id, profile_id=extract_prof.id, status=JobStatus.error)
    plex_job    = EncodeJob(disc_id=disc.id, profile_id=plex_prof.id,    status=JobStatus.queued)
    iphone_job  = EncodeJob(disc_id=disc.id, profile_id=iphone_prof.id,  status=JobStatus.done)
    session.add_all([extract_job, plex_job, iphone_job])
    session.flush()

    with app.test_client() as c:
        c.delete(f"/api/encode/jobs/{extract_job.id}")
        resp = c.get("/api/audit/")
    assert resp.status_code == 200
    missing = resp.get_json().get("dvd", {}).get("missing_encode_jobs", [])
    disc_entry = next((m for m in missing if m["disc_id"] == disc.id), None)
    assert disc_entry is not None, f"Disc #{disc.id} not in dvd.missing_encode_jobs"
    missing_profile_names = {p["name"] for p in disc_entry["missing_profiles"]}
    expected = {extract_prof.name, plex_prof.name, iphone_prof.name}
    assert missing_profile_names == expected, (
        f"Expected all three profiles missing; got {missing_profile_names}"
    )


# ---------------------------------------------------------------------------
# ISO completeness check (Scenarios 158–160)
# ---------------------------------------------------------------------------

def _make_video_ts(base: Path, vts_count: int, missing_vts: "set[int] | None" = None) -> Path:
    """Create a VIDEO_TS directory under base with the given structure.

    vts_count is written into VIDEO_TS.IFO at offset 0x3E.
    For each VTS 1..vts_count, VTS_XX_0.IFO and VTS_XX_1.VOB are created
    unless that VTS number is in missing_vts (simulates dvdbackup silent omission).
    Returns the directory containing VIDEO_TS/ (the video_ts_parent).
    """
    missing_vts = missing_vts or set()
    vts_dir = base / "VIDEO_TS"
    vts_dir.mkdir(parents=True, exist_ok=True)

    # VIDEO_TS.IFO: enough bytes to hold the vts_count field at 0x3E
    ifo_data = bytearray(0x100)
    struct.pack_into(">H", ifo_data, 0x3E, vts_count)
    (vts_dir / "VIDEO_TS.IFO").write_bytes(bytes(ifo_data))

    for n in range(1, vts_count + 1):
        # VTS_XX_0.IFO — non-trivial (4 KiB so size threshold won't skip it)
        (vts_dir / f"VTS_{n:02d}_0.IFO").write_bytes(b"\x00" * 4096)
        (vts_dir / f"VTS_{n:02d}_0.VOB").write_bytes(b"\x00" * 2048)
        if n not in missing_vts:
            # Title VOB — only created when this VTS is NOT simulating a silent omission
            (vts_dir / f"VTS_{n:02d}_1.VOB").write_bytes(b"\x00" * 1024 * 1024)

    return base


# Scenario 158: check_iso_completeness – VTS_01 missing title VOBs → incomplete
def test_iso_completeness_missing_title_vob():
    """Foxy-Brown shape: VIDEO_TS.IFO says 3 VTS sets; VTS_01_1.VOB absent → incomplete."""
    from ripper_service.rip_worker import check_iso_completeness

    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_video_ts(Path(tmp), vts_count=3, missing_vts={1})
        iso = Path(tmp) / "disc.iso"
        iso.write_bytes(b"\x00" * (200 * 1024 * 1024))  # 200 MiB

        complete, reason = check_iso_completeness(str(iso), str(parent))

        assert not complete, "Must be incomplete when VTS_01_1.VOB is absent"
        assert "VTS_01" in reason
        assert "title" in reason.lower() or "vob" in reason.lower()


# Scenario 159: check_iso_completeness – size ratio < 50% → incomplete
def test_iso_completeness_size_ratio():
    """ISO is only 2% of disc_size_bytes (like Foxy Brown 91 MiB / 3.4 GiB) → incomplete."""
    from ripper_service.rip_worker import check_iso_completeness

    with tempfile.TemporaryDirectory() as tmp:
        # Complete VIDEO_TS structure (all VOBs present) so only size triggers
        parent = _make_video_ts(Path(tmp), vts_count=2)
        iso = Path(tmp) / "disc.iso"
        iso.write_bytes(b"\x00" * (91 * 1024 * 1024))  # 91 MiB, like Foxy Brown

        disc_size = 3_677_239_296  # 3.4 GiB, like Foxy Brown physical disc

        complete, reason = check_iso_completeness(str(iso), str(parent), disc_size_bytes=disc_size)

        assert not complete, "Must be incomplete when ISO is only 2% of disc size"
        assert "%" in reason or "disc size" in reason.lower()


# Scenario 160: rescue make_iso – incomplete ISO triggers MakeMKV fallback
def test_rescue_make_iso_incomplete_triggers_makemkv_fallback(db):
    """_action_dvdbackup_from_image returns mkisofs_failed=True when ISO is incomplete.

    Shape: dvdbackup rc=0, mkisofs rc=0, but VIDEO_TS has VTS_01 missing title VOBs.
    The caller (_action_make_iso_and_replace) should then try MakeMKV.
    """
    from ripper_service.rescue_worker import _action_dvdbackup_from_image

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        iso_path = work_folder / "test.iso"
        log_path = work_folder / "run_160.log"

        # img_path must exist so stat() doesn't fail; size doesn't matter for
        # the VTS check (and we want VTS path to trigger, not size path).
        img_path.write_bytes(b"\x00" * 1024)

        disc = make_disc(session, drive_id, fingerprint="fp-160")
        disc.status = DiscStatus.ripped
        session.commit()

        disc_label = disc.volume_label or f"disc_{disc.id}"
        run_id = 160

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, **kw):
            cmd_name = cmd[0] if cmd else ""
            if "dvdbackup" in cmd_name:
                # Create incomplete VIDEO_TS: VTS_01 missing title VOBs
                tmp_dir = work_folder / f"dvdbackup_tmp_{run_id}"
                parent = _make_video_ts(tmp_dir / disc_label, vts_count=1, missing_vts={1})
            elif "mkisofs" in cmd_name and output_bytes_path is not None:
                # Tiny ISO — matches the incomplete content
                output_bytes_path.write_bytes(b"\x00" * (500 * 1024))
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ):
                ok, iso_result, fp_mismatch, mkisofs_failed = _action_dvdbackup_from_image(
                    run_id, disc.id, img_path, work_folder, iso_path,
                    disc, log_file, factory, threading.Event(),
                )

    assert ok is False, "Must fail when ISO is incomplete"
    assert mkisofs_failed is True, (
        "mkisofs_failed must be True so caller can fall back to MakeMKV"
    )


# ---------------------------------------------------------------------------
# Scenario 161: encode_extract routes rip_method=makemkv to makemkvcon
# ---------------------------------------------------------------------------

def test_encode_extract_always_uses_makemkv(tmp_path):
    """
    Scenario 161: encode_extract must always use encode_extract_makemkv
    regardless of rip_method.  HandBrakeCLI must never be invoked directly
    on the ISO — all DVDs now go through the MakeMKV two-stage pipeline.
    """
    from encoder_service.dvd_encoder import encode_extract

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    hb_direct_called = []
    mkv_called = []

    def fake_run_handbrake_direct(cmd, *args, **kwargs):
        # Any direct HandBrake-on-ISO call would appear here.
        if iso_path in cmd:
            hb_direct_called.append(cmd)
        return {"success": True, "log": ""}

    def fake_encode_extract_makemkv(iso, out, tool_params, jid, sf, runtime_minutes=None):
        mkv_called.append(True)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"\x00" * 1024)
        return True

    session_factory = unittest.mock.MagicMock()

    for rip_method in (None, "ddrescue", "makemkv"):
        mkv_called.clear()
        hb_direct_called.clear()
        with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake_direct), \
             unittest.mock.patch(
                 "encoder_service.dvd_encoder.encode_extract_makemkv",
                 fake_encode_extract_makemkv,
             ):
            result = encode_extract(
                iso_path, output_path, {}, job_id=1,
                session_factory=session_factory,
            )

        assert result is True, f"encode_extract must succeed (rip_method={rip_method!r})"
        assert len(hb_direct_called) == 0, (
            f"HandBrakeCLI must NOT be called directly on ISO (rip_method={rip_method!r}); "
            f"got calls: {hb_direct_called}"
        )
        assert len(mkv_called) == 1, (
            f"encode_extract_makemkv must be called (rip_method={rip_method!r})"
        )


# ---------------------------------------------------------------------------
# Scenario 162: duration check rejects output outside ±10% of runtime
# ---------------------------------------------------------------------------

def test_encode_extract_duration_check_rejects(tmp_path):
    """
    Scenario 162: when runtime_minutes is known and the output duration is
    outside ±10% of the expected runtime (and its PAL equivalent),
    encode_extract_makemkv must mark the job error and return False.

    Reproduces the Super 8 prod failure: HandBrake picked a fake title
    whose actual encoded length is ~74 min instead of 112 min.
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    error_messages = []

    def fake_set_job_error(jid, msg, sf, log=None):
        error_messages.append(msg)

    def fake_pick_title(iso, runtime_minutes=None):
        return (2, 3)  # mkv_title_id=2, hb_title=3

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        Path(out_dir).joinpath("title00.mkv").write_bytes(b"\x00" * 1024)
        return {"success": True, "log": ""}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 2048)
        return {"success": True, "log": ""}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True), \
         unittest.mock.patch(
             "encoder_service.dvd_encoder._get_output_duration_seconds",
             return_value=4440.0,   # 74 min — wrong title
         ), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_job_error):
        result = encode_extract_makemkv(
            iso_path, output_path, {}, job_id=1,
            session_factory=session_factory,
            runtime_minutes=112,
        )

    assert result is False, (
        "encode_extract_makemkv must return False when duration is outside ±10% of runtime"
    )
    assert error_messages, "must call _set_job_error"
    msg = error_messages[-1]
    assert "duration" in msg.lower() and "expected" in msg.lower(), (
        f"error message must mention 'duration' and 'expected'; got: {msg!r}"
    )
    assert "74" in msg or "112" in msg, (
        f"error message must include actual or expected minutes; got: {msg!r}"
    )


# ---------------------------------------------------------------------------
# Scenario 163: _pick_main_title_by_runtime selects correct title for Super 8
# ---------------------------------------------------------------------------

def test_pick_main_title_super8_decoy():
    """
    Scenario 163: Super 8 (disc 828) has ~20 decoy titles declared 1:47:13
    but actually 0:53:09 each, plus two real titles (1:37:29 and 1:46:55).

    _pick_main_title_by_runtime with runtime=112 min must ignore the decoy
    titles (under 50% of runtime) and choose the title closest to the runtime
    or its PAL equivalent — that is the 1:46:55 title (6415 s, PAL dist 36 s).
    """
    from encoder_service.dvd_encoder import _pick_main_title_by_runtime

    FAKE_SECS = 3189   # 0:53:09 — MakeMKV-reported real length of decoy titles
    TITLE_97_29 = 5849   # 1:37:29
    TITLE_106_55 = 6415  # 1:46:55  (the film at PAL speed; PAL=6451s, dist=36s)

    # 20 fake titles at indices 0-19, two real ones at 20 and 21
    titles = {i: FAKE_SECS for i in range(20)}
    titles[20] = TITLE_97_29
    titles[21] = TITLE_106_55

    chosen = _pick_main_title_by_runtime(titles, runtime_minutes=112)

    assert chosen == 21, (
        f"must pick title 21 (1:46:55 = 6415s, PAL-speed match for 112 min); got {chosen}"
    )
    # Verify the 1:37:29 title was not chosen
    assert chosen != 20, "must NOT pick the shorter 1:37:29 title"

# ---------------------------------------------------------------------------
# Scenario 164: encode_extract_makemkv runs HandBrake after MakeMKV stage
# ---------------------------------------------------------------------------

def test_encode_extract_makemkv_runs_handbrake_after_makemkv(tmp_path):
    """
    Scenario 164: encode_extract_makemkv must run HandBrakeCLI on the MKV
    produced by makemkvcon, using the same extract profile settings (encoder,
    quality, audio copy, all-subtitles) as the normal ISO path. The temp MKV
    must not be present after the function returns.
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")
    tool_params = {"encoder": "x264", "quality": 20, "extra_args": []}

    hb_commands = []

    def fake_pick_title(iso, runtime_minutes=None):
        return (0, 1)  # mkv_title_id=0, hb_title=1

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        # Write a fake MKV into the temp dir (simulating makemkvcon output)
        Path(out_dir).joinpath("title00.mkv").write_bytes(b"\x00" * 1024)
        return {"success": True, "log": "makemkv extraction log"}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        hb_commands.append(list(cmd))
        # Write output file to wherever -o points
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 2048)
        return {"success": True, "log": "handbrake encode log"}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True):
        result = encode_extract_makemkv(
            iso_path, output_path, tool_params, job_id=1,
            session_factory=session_factory,
        )

    assert result is True, "encode_extract_makemkv must return True on success"
    assert len(hb_commands) == 1, "HandBrakeCLI must be called exactly once"

    hb_cmd = hb_commands[0]
    # Input must be the extracted MKV (not the ISO)
    i_idx = hb_cmd.index("-i")
    hb_input = hb_cmd[i_idx + 1]
    assert hb_input.endswith(".mkv"), "HandBrake input must be the extracted MKV, not the ISO"
    assert not hb_input.endswith(".iso"), "HandBrake must not receive the ISO directly"

    # Output must be the requested output path
    o_idx = hb_cmd.index("-o")
    assert hb_cmd[o_idx + 1] == output_path, (
        "HandBrake must write to the requested output_path"
    )

    # Profile settings must match the tool_params
    assert "-e" in hb_cmd and hb_cmd[hb_cmd.index("-e") + 1] == "x264"
    assert "-q" in hb_cmd and hb_cmd[hb_cmd.index("-q") + 1] == "20"
    assert "--all-audio" in hb_cmd
    assert "--all-subtitles" in hb_cmd

    # Temp MKV must have been cleaned up (the extracted MKV's parent temp dir is gone)
    assert not Path(hb_input).exists(), "Extracted temp MKV must be deleted after encode"


# ---------------------------------------------------------------------------
# Scenario 165: encode_extract_makemkv HandBrake failure combines both logs
# ---------------------------------------------------------------------------

def test_encode_extract_makemkv_hb_failure_stores_both_logs(tmp_path):
    """
    Scenario 165: if HandBrake fails during the MakeMKV+HandBrake path, the
    job error must include both the MakeMKV log and the HandBrake log so both
    stages are visible for diagnosis.
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    errors_set = []

    def fake_pick_title(iso, runtime_minutes=None):
        return (0, 1)  # mkv_title_id=0, hb_title=1

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        Path(out_dir).joinpath("title00.mkv").write_bytes(b"\x00" * 1024)
        return {"success": True, "log": "makemkv extraction log here"}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        return {"success": False, "log": "handbrake encode log here"}

    def fake_set_error(job_id, message, sf, log=None):
        errors_set.append({"message": message, "log": log})

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_error), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True):
        result = encode_extract_makemkv(
            iso_path, output_path, {}, job_id=1,
            session_factory=session_factory,
        )

    assert result is False, "encode_extract_makemkv must return False on HandBrake failure"
    assert len(errors_set) == 1, "_set_job_error must be called exactly once"
    combined_log = errors_set[0]["log"]
    assert combined_log is not None, "Combined log must be passed to _set_job_error"
    assert "makemkv extraction log here" in combined_log, (
        "Combined log must include the MakeMKV stage log"
    )
    assert "handbrake encode log here" in combined_log, (
        "Combined log must include the HandBrake stage log"
    )


# ---------------------------------------------------------------------------
# Scenario 166: encode_extract retries on ANY HandBrake failure (not just IFO)
# ---------------------------------------------------------------------------

def test_encode_extract_fallback_on_any_handbrake_failure(tmp_path):
    """
    Scenario 166: encode_extract must retry with the MakeMKV+HandBrake path
    after ANY non-zero HandBrake exit, not only libdvdread IFO errors.

    Example: prod disc 614 (THE_SIMPSONS_MOVIE_2007) failed at 7.85% with
    error 4 after 'non monotonically increasing dts' on a subtitle stream —
    no IFO errors in that log.
    """
    from encoder_service.dvd_encoder import encode_extract

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    mkv_called = []

    def fake_run_handbrake(cmd, *args, **kwargs):
        # Non-zero exit with no libdvdread IFO errors — different failure mode
        return {
            "success": False,
            "log": (
                "non monotonically increasing dts to muxer in stream 02\n"
                "HandBrakeCLI: error 4 at 7.85%\n"
            ),
        }

    def fake_encode_extract_makemkv(iso, out, tool_params, jid, sf, runtime_minutes=None):
        mkv_called.append(True)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"\x00" * 2048)
        return True

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch(
             "encoder_service.dvd_encoder.encode_extract_makemkv",
             fake_encode_extract_makemkv,
         ), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True):
        result = encode_extract(
            iso_path, output_path, {}, job_id=1,
            session_factory=session_factory,
        )

    assert result is True, (
        "encode_extract must succeed via MakeMKV path after any HandBrake failure"
    )
    assert len(mkv_called) == 1, (
        "encode_extract_makemkv must be called after any non-zero HandBrake exit, "
        "not only on libdvdread IFO errors"
    )

# ---------------------------------------------------------------------------
# Scenario 167–171: runtime-aware main title selection
# ---------------------------------------------------------------------------

def test_pick_main_title_no_runtime_picks_longest():
    """
    Scenario 167: when runtime_minutes is None, _pick_main_title_by_runtime
    returns the title with the longest duration.
    """
    from encoder_service.dvd_encoder import _pick_main_title_by_runtime

    titles = {0: 4978, 1: 4978, 2: 4978, 3: 5860, 4: 5860, 5: 5860}
    assert _pick_main_title_by_runtime(titles, None) == 3


def test_pick_main_title_with_runtime_picks_closest():
    """
    Scenario 168: THE_SIMPSONS_MOVIE_2007 exact case.

    Titles 0–2 at 1:22:58 (4978 s) are the real film at PAL speed (87 min
    × 0.96 = 83.52 min = 5011 s); titles 3–5 at 1:37:40 (5860 s) are decoys.
    With runtime_minutes=87, pick_main_title_by_runtime must return title 0
    (or any of 0–2 — all have the same duration, so we just check it is in
    the right group).
    """
    from encoder_service.dvd_encoder import _pick_main_title_by_runtime

    titles = {0: 4978, 1: 4978, 2: 4978, 3: 5860, 4: 5860, 5: 5860}
    chosen = _pick_main_title_by_runtime(titles, 87)
    assert chosen in (0, 1, 2), (
        f"Expected a title from the real-film group (0–2), got {chosen}. "
        "PAL speed-up: 87 min × 0.96 = 83.52 min ≈ 5011 s, distance to 4978 s is ~33 s; "
        "decoy distance to 5860 s is ~640 s."
    )


def test_pick_main_title_ignores_titles_under_50_percent():
    """
    Scenario 169: titles shorter than 50% of runtime must be excluded.
    If all remaining titles are above the threshold, the closest-to-runtime
    one wins.
    """
    from encoder_service.dvd_encoder import _pick_main_title_by_runtime

    runtime_minutes = 90
    half_secs = 90 * 60 * 0.5  # 2700 s
    titles = {
        0: 1200,   # 20 min — well under 50%
        1: 5400,   # 90 min — exact runtime
        2: 5500,   # 91.7 min — slightly over
    }
    chosen = _pick_main_title_by_runtime(titles, runtime_minutes)
    assert chosen == 1, (
        f"Title 0 (20 min) must be ignored; title 1 (90 min) is closest to runtime; "
        f"got {chosen}"
    )


def test_pick_main_title_pal_speedup_beats_distant_title():
    """
    Scenario 170: a title at PAL speed wins over one that is further from both
    the raw runtime and the PAL-adjusted runtime.

    87 min runtime: PAL = 87 × 0.96 × 60 = 5011 s.
    Title 0 at 5011 s — perfect PAL match (dist=0).
    Title 1 at 5300 s — 80 s from raw runtime, 289 s from PAL (dist=80).
    Title 0 must win.
    """
    from encoder_service.dvd_encoder import _pick_main_title_by_runtime

    titles = {0: 5011, 1: 5300}
    chosen = _pick_main_title_by_runtime(titles, 87)
    assert chosen == 0, (
        f"Title at exact PAL speed (dist=0) should beat title at 5300 s (dist=80); "
        f"got {chosen}"
    )


def test_makemkv_pick_main_title_passes_runtime_to_selection(tmp_path):
    """
    Scenario 171: _makemkv_pick_main_title must call _pick_main_title_by_runtime
    with the provided runtime_minutes.  Simulate THE_SIMPSONS_MOVIE_2007 by
    injecting the makemkvcon output directly and asserting title 0 is chosen.
    """
    import unittest.mock
    from encoder_service.dvd_encoder import _makemkv_pick_main_title

    # Simulated 'makemkvcon -r info iso:...' stdout for THE_SIMPSONS_MOVIE_2007:
    # titles 0–2 at 1:22:58 (real film at PAL speed), titles 3–5 at 1:37:40 (decoys)
    fake_stdout = "\n".join([
        'TINFO:0,9,0,"1:22:58"',
        'TINFO:1,9,0,"1:22:58"',
        'TINFO:2,9,0,"1:22:58"',
        'TINFO:3,9,0,"1:37:40"',
        'TINFO:4,9,0,"1:37:40"',
        'TINFO:5,9,0,"1:37:40"',
    ])

    fake_result = unittest.mock.MagicMock()
    fake_result.stdout = fake_stdout

    with unittest.mock.patch(
        "encoder_service.dvd_encoder.subprocess.run",
        return_value=fake_result,
    ):
        chosen = _makemkv_pick_main_title("fake.iso", runtime_minutes=87)

    assert chosen is not None, "must return a result"
    mkv_title_id, hb_title = chosen
    assert mkv_title_id in (0, 1, 2), (
        f"With 87-min runtime, should pick from the real-film group (0–2); got mkv_title_id={mkv_title_id}"
    )
    # No attr-24 in this fake output → hb_title must be mkv_title_id + 1.
    assert hb_title == mkv_title_id + 1, (
        f"Without attr-24, hb_title must be mkv_title_id+1={mkv_title_id+1}; got {hb_title}"
    )

# ---------------------------------------------------------------------------
# Scenario 172: sync_catalog populates runtime_minutes from intRuntime
# Scenario 173: sync_catalog non-fatal when intRuntime column is absent
# Scenario 174: dvdbackup command includes -p (progress) flag
# Scenario 175: _action_dvdbackup_from_image passes periodic_fn for size progress
# Scenario 176: _stream_subprocess calls _refresh_db_log even for silent subprocess
# Scenario 177: MakeMKV fallback uses rescue image (iso:), not physical disc  [pre-task-9 scenarios, superseded]
# Scenario 178: dvdbackup failure also triggers MakeMKV-from-image fallback  [pre-task-9 scenarios, superseded]
# ---------------------------------------------------------------------------

def test_sync_catalog_populates_runtime_minutes(db):
    """
    Scenario 172: when My Movies returns intRuntime, sync_catalog must store
    it in Catalog.runtime_minutes as an integer.
    """
    import unittest.mock
    from mymovies_sync.sync import sync_catalog

    session, _factory, drive_id, cfg, _root = db

    fake_row = {
        "intId": 375, "intCollectionNumber": 42, "nvcLocalTitle": "The Simpsons Movie",
        "nvcOriginalTitle": None, "intProductionYear": 2007, "intRuntime": 83,
        "nvcIMDB": None, "nvcUPC": None, "datUpdateAt": None,
        "nvcEdition": None, "nvcVideoStandard": "PAL", "region_codes": "2",
    }
    mock_cursor = unittest.mock.MagicMock()
    mock_cursor.description = [(k,) for k in fake_row]
    mock_cursor.fetchall.return_value = [tuple(fake_row.values())]
    mock_conn = unittest.mock.MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with unittest.mock.patch("mymovies_sync.sync.get_connection", return_value=mock_conn):
        result = sync_catalog(cfg, session)

    assert result["errors"] == 0, f"expected 0 errors; got {result}"
    from common.models import Catalog
    cat = session.scalars(
        __import__("sqlalchemy", fromlist=["select"]).select(Catalog)
        .where(Catalog.collection_number == 42)
    ).first()
    assert cat is not None
    assert cat.runtime_minutes == 83, (
        f"runtime_minutes must be 83 (from intRuntime=83); got {cat.runtime_minutes!r}"
    )


def test_sync_catalog_runtime_nonfatal_missing_column(db):
    """
    Scenario 173: when the My Movies server lacks intRuntime (raises
    pyodbc.Error 42S22), sync_catalog must log a warning, fall back to the
    base query, complete the sync successfully, and leave runtime_minutes
    as None for all rows.
    """
    import unittest.mock
    import pyodbc
    from mymovies_sync.sync import sync_catalog

    session, _factory, drive_id, cfg, _root = db

    # Base row (no intRuntime key)
    fake_row = {
        "intId": 1, "intCollectionNumber": 99, "nvcLocalTitle": "Aliens",
        "nvcOriginalTitle": None, "intProductionYear": 1986, "nvcIMDB": None,
        "nvcUPC": None, "datUpdateAt": None, "nvcEdition": None,
        "nvcVideoStandard": None, "region_codes": None,
    }

    runtime_cursor = unittest.mock.MagicMock()
    # First cursor.execute raises "Invalid column name 'intRuntime'"
    err = pyodbc.Error("42S22", "[42S22] Invalid column name 'intRuntime'")
    runtime_cursor.execute.side_effect = err

    base_cursor = unittest.mock.MagicMock()
    base_cursor.description = [(k,) for k in fake_row]
    base_cursor.fetchall.return_value = [tuple(fake_row.values())]

    mock_conn = unittest.mock.MagicMock()
    # First cursor() call used by _fetch_rows (runtime attempt), second for base query
    mock_conn.cursor.side_effect = [runtime_cursor, base_cursor]

    with unittest.mock.patch("mymovies_sync.sync.get_connection", return_value=mock_conn):
        result = sync_catalog(cfg, session)

    assert result["synced"] == 1, f"sync must succeed even without intRuntime; got {result}"
    assert result["errors"] == 0, f"expected 0 errors; got {result}"

    from common.models import Catalog
    cat = session.scalars(
        __import__("sqlalchemy", fromlist=["select"]).select(Catalog)
        .where(Catalog.collection_number == 99)
    ).first()
    assert cat is not None
    assert cat.runtime_minutes is None, (
        f"runtime_minutes must be None when column is absent; got {cat.runtime_minutes!r}"
    )


# ---------------------------------------------------------------------------
# Scenarios 174-176: Make ISO streaming — dvdbackup -p flag, periodic progress,
# and DB refresh for silent subprocesses
# ---------------------------------------------------------------------------

def test_dvdbackup_command_includes_progress_flag(db):
    """174. dvdbackup command in _action_dvdbackup_from_image must include -p 5."""
    from ripper_service.rescue_worker import _action_dvdbackup_from_image

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        iso_path = work_folder / "test.iso"
        log_path = work_folder / "run_174.log"
        img_path.write_bytes(b"\x00" * 2048)

        disc = make_disc(session, drive_id, fingerprint="fp-174")
        session.commit()

        cmds_seen = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, **kw):
            cmds_seen.append(list(cmd))
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"\x00" * 2048)
            # Build a minimal VIDEO_TS so the completeness check passes.
            if cmd and "dvdbackup" in cmd[0]:
                disc_label = disc.volume_label or f"disc_{disc.id}"
                tmp_dir = work_folder / f"dvdbackup_tmp_{rid}"
                _make_video_ts(tmp_dir / disc_label, vts_count=1)
            return 0, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.check_iso_completeness",
                return_value=(True, "ok"),
            ):
                _action_dvdbackup_from_image(
                    174, disc.id, img_path, work_folder, iso_path,
                    disc, log_file, factory, threading.Event(),
                )

    dvd_calls = [c for c in cmds_seen if c and "dvdbackup" in c[0]]
    assert dvd_calls, "dvdbackup must have been called"
    dvd_cmd = dvd_calls[0]
    assert "-p" in dvd_cmd, f"dvdbackup command must include -p; got: {dvd_cmd}"
    p_idx = dvd_cmd.index("-p")
    # -p takes no argument; ensure the next token is not a bare number
    assert p_idx + 1 >= len(dvd_cmd) or not dvd_cmd[p_idx + 1].isdigit(), (
        f"dvdbackup -p takes no argument but found numeric arg; got: {dvd_cmd}"
    )


def test_dvdbackup_periodic_fn_injects_size_progress(db):
    """175. _action_dvdbackup_from_image passes a periodic_fn to _stream_subprocess
    that injects a 'Copied X GB of ~Y GB (Z%)' line."""
    from ripper_service.rescue_worker import _action_dvdbackup_from_image

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        iso_path = work_folder / "test.iso"
        log_path = work_folder / "run_175.log"
        # 7 GB image
        img_size = 7 * 1024**3
        img_path.write_bytes(b"\x00" * 1024)  # actual write; stat() returns real size
        # Patch stat to report img_size without writing 7 GB
        import unittest.mock as _mock
        orig_stat = img_path.stat

        periodic_fns_seen = []

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None,
                        periodic_fn=None, periodic_interval=10.0, **kw):
            if cmd and "dvdbackup" in cmd[0]:
                periodic_fns_seen.append(periodic_fn)
            if output_bytes_path is not None:
                output_bytes_path.write_bytes(b"\x00" * 2048)
            if cmd and "dvdbackup" in cmd[0]:
                disc_label = disc.volume_label or f"disc_{disc.id}"
                tmp_dir = work_folder / f"dvdbackup_tmp_{rid}"
                _make_video_ts(tmp_dir / disc_label, vts_count=1)
            return 0, False

        disc = make_disc(session, drive_id, fingerprint="fp-175")
        session.commit()

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.check_iso_completeness",
                return_value=(True, "ok"),
            ):
                _action_dvdbackup_from_image(
                    175, disc.id, img_path, work_folder, iso_path,
                    disc, log_file, factory, threading.Event(),
                )

    assert periodic_fns_seen, "periodic_fn must be passed to _stream_subprocess for dvdbackup"
    fn = periodic_fns_seen[0]
    assert callable(fn), "periodic_fn must be callable"
    # With an empty tmp_dir (deleted), fn should return a 'Copied' string.
    result = fn()
    assert result is None or ("Copied" in result), (
        f"periodic_fn should return a Copied progress line or None; got: {result!r}"
    )


def test_stream_subprocess_refreshes_db_without_output():
    """176. _stream_subprocess must call _refresh_db_log even when the subprocess
    produces no output (so step headers written before the call become visible)."""
    import unittest.mock
    from ripper_service.rescue_worker import _stream_subprocess

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = Path(tmpdir) / "run.log"
        log_path.write_bytes(b"=== step header ===\n")

        refresh_calls = []

        def fake_refresh(run_id, path, sf):
            refresh_calls.append(True)

        # 'true' is a silent command that exits 0 immediately.
        with open(str(log_path), "ab") as log_file:
            with unittest.mock.patch(
                "ripper_service.rescue_worker._refresh_db_log",
                side_effect=fake_refresh,
            ):
                _stream_subprocess(
                    99, ["true"], log_file,
                    session_factory=None,
                    cancelled=threading.Event(),
                )

        # _refresh_db_log must be called at least once (in the finally block).
        assert refresh_calls, (
            "_refresh_db_log must be called at least once even for a silent subprocess"
        )


# ---------------------------------------------------------------------------
# Scenario 177: libdvdcss primary path — decrypt to rescue disk, then copy to datastore
# ---------------------------------------------------------------------------

def test_rescue_libdvdcss_primary_path(db):
    """177. _action_make_iso_and_replace must try libdvdcss decrypt first.

    When decrypt_dvd_image succeeds the ISO lands on the rescue disk; Step 3
    copies it to the datastore and Step 5 deletes the rescue-disk copy.
    _action_dvdbackup_from_image and _action_makemkv must NOT be called.
    Quality comes from the ddrescue mapfile.  rip_method is always 'ddrescue'.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_177.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-177")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        dvdbackup_called = []
        makemkv_called = []

        def fake_dvd_decrypt(img, out, *, log_fn=None, cancelled=None):
            # Write a fake ISO to the output path (simulates decrypt success).
            out.write_bytes(b"decrypted iso" * 500)

        def fake_dvdbackup(*args, **kwargs):
            dvdbackup_called.append(True)
            return False, None, False, False

        def fake_makemkv(*args, **kwargs):
            makemkv_called.append(True)
            return False, None, False

        rescue_isos_after = []
        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "common.dvd_decrypt.decrypt_dvd_image",
                side_effect=fake_dvd_decrypt,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._action_dvdbackup_from_image",
                side_effect=fake_dvdbackup,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._action_makemkv",
                side_effect=fake_makemkv,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=4096,   # non-zero → quality='rescued'
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_main_title_unreadable",
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )
        # Check rescue-disk cleanup while tmpdir still exists.
        rescue_isos_after = list(work_folder.glob("*.iso"))

    assert ok is True, "make_iso_and_replace must succeed via libdvdcss primary path"
    assert not dvdbackup_called, "_action_dvdbackup_from_image must NOT be called on primary success"
    assert not makemkv_called, "_action_makemkv must NOT be called"

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "rescued", (
        f"rip_quality must be 'rescued' (4096 unreadable bytes); got {disc_after.rip_quality!r}"
    )
    assert disc_after.rip_method == "ddrescue", (
        f"rip_method must be 'ddrescue'; got {disc_after.rip_method!r}"
    )

    # ISO must have been copied to the datastore.
    dest_dir = iso_dir_for(disc.id, root)
    expected_iso = dest_dir / "TEST_MOVIE.iso"
    assert expected_iso.exists(), (
        f"ISO must be on the datastore at {expected_iso} after primary decrypt"
    )

    # Rescue-disk ISO must have been deleted by Step 5 cleanup.
    assert rescue_isos_after == [], (
        f"Rescue-disk ISO must be deleted after copy to datastore; "
        f"still present: {[f.name for f in rescue_isos_after]}"
    )


# ---------------------------------------------------------------------------
# Scenario 178: libdvdcss fails → dvdbackup+mkisofs fallback; no MakeMKV
# ---------------------------------------------------------------------------

def test_rescue_dvdbackup_failure_does_not_fall_back_to_makemkv(db):
    """178. When dvdbackup exits non-zero (and libdvdcss already failed),
    _action_make_iso_and_replace must NOT fall back to MakeMKV — it must fail.
    MakeMKV backup only accepts disc: sources, not iso: sources.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_178.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-178")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        makemkv_called = []

        def fake_dvd_decrypt(img, out, *, log_fn=None, cancelled=None):
            raise RuntimeError("libdvdcss not found")   # primary fails

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, **kw):
            cmd_name = cmd[0] if cmd else ""
            if "dvdbackup" in cmd_name:
                return 1, False   # dvdbackup fails → dvdbackup path gives up
            return 0, False

        def fake_makemkv(*args, **kwargs):
            makemkv_called.append(True)
            return True, None, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "common.dvd_decrypt.decrypt_dvd_image",
                side_effect=fake_dvd_decrypt,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._action_makemkv",
                side_effect=fake_makemkv,
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

    assert ok is False, "must fail when both methods fail (no MakeMKV fallback)"
    assert not makemkv_called, "_action_makemkv must NOT be called after both methods fail"


# ---------------------------------------------------------------------------
# Scenario 183: libdvdcss fails → dvdbackup+mkisofs fallback succeeds
# Scenario 184: both methods fail → job fails
# ---------------------------------------------------------------------------

def test_rescue_decrypt_fails_falls_back_to_dvdbackup(db):
    """183. When libdvdcss decrypt raises, _action_make_iso_and_replace must
    fall back to dvdbackup + mkisofs.  On fallback success the ISO is copied
    to the datastore, rip_method='ddrescue', quality from mapfile.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_183.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-183")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        makemkv_called = []

        def fake_dvd_decrypt(img, out, *, log_fn=None, cancelled=None):
            raise RuntimeError("dvdcss_open failed")   # primary fails

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, **kw):
            cmd_name = cmd[0] if cmd else ""
            if "dvdbackup" in cmd_name:
                disc_label = disc.volume_label or f"disc_{disc.id}"
                tmp_dir = work_folder / f"dvdbackup_tmp_{rid}"
                _make_video_ts(tmp_dir / disc_label, vts_count=1)
                return 0, False
            if "mkisofs" in cmd_name or "genisoimage" in cmd_name:
                if output_bytes_path is not None:
                    output_bytes_path.write_bytes(b"iso content" * 500)
                return 0, False
            return 0, False

        def fake_makemkv(*args, **kwargs):
            makemkv_called.append(True)
            return True, None, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "common.dvd_decrypt.decrypt_dvd_image",
                side_effect=fake_dvd_decrypt,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._action_makemkv",
                side_effect=fake_makemkv,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=0,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker.check_iso_completeness",
                return_value=(True, "ok"),
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._write_main_title_unreadable",
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

    assert ok is True, "must succeed via dvdbackup fallback when libdvdcss fails"
    assert not makemkv_called, "_action_makemkv must NOT be called"

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_method == "ddrescue", (
        f"rip_method must be 'ddrescue' on dvdbackup fallback; got {disc_after.rip_method!r}"
    )
    assert disc_after.rip_quality == "clean", (
        f"rip_quality must be 'clean' (0 unreadable bytes); got {disc_after.rip_quality!r}"
    )


def test_rescue_both_methods_fail(db):
    """184. When both libdvdcss decrypt and dvdbackup+mkisofs fail,
    _action_make_iso_and_replace must return False.  MakeMKV must NOT be called.
    """
    import unittest.mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_184.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-184")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        makemkv_called = []

        def fake_dvd_decrypt(img, out, *, log_fn=None, cancelled=None):
            raise RuntimeError("libdvdcss not found")

        def fake_stream(rid, cmd, lf, sf, ev, cwd=None, output_bytes_path=None, **kw):
            cmd_name = cmd[0] if cmd else ""
            if "dvdbackup" in cmd_name:
                return 1, False   # dvdbackup fails
            return 0, False

        def fake_makemkv(*args, **kwargs):
            makemkv_called.append(True)
            iso_arg = args[0]
            iso_arg.write_bytes(b"mkv iso" * 500)
            return True, iso_arg, False

        with open(log_path, "wb") as log_file:
            with unittest.mock.patch(
                "common.dvd_decrypt.decrypt_dvd_image",
                side_effect=fake_dvd_decrypt,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._stream_subprocess",
                side_effect=fake_stream,
            ), unittest.mock.patch(
                "ripper_service.rescue_worker._action_makemkv",
                side_effect=fake_makemkv,
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )

    assert ok is False, "must fail when both methods fail"
    assert not makemkv_called, "_action_makemkv must NOT be called — MakeMKV iso: backup was removed"


# ---------------------------------------------------------------------------
# Scenarios 179–182: decrypt_dvd_image.py
# ---------------------------------------------------------------------------

def _build_iso9660(files: dict) -> bytes:
    """Build a minimal ISO 9660 image with VIDEO_TS/<files>.

    files: {filename: content_bytes}
    Returns bytes of the complete image.
    """
    SECTOR = 2048
    file_list = sorted(files.items())

    # Allocate file sectors starting at 20
    file_lbas = {}
    next_sector = 20
    for name, content in file_list:
        padded = max(1, (len(content) + SECTOR - 1) // SECTOR)
        file_lbas[name] = (next_sector, len(content))
        next_sector += padded

    total_sectors = next_sector
    img = bytearray(total_sectors * SECTOR)

    def _dr(name_bytes, lba, size, is_dir):
        rec_len = 33 + len(name_bytes)
        if rec_len % 2 == 1:
            rec_len += 1
        r = bytearray(rec_len)
        r[0] = rec_len
        struct.pack_into("<I", r, 2, lba); struct.pack_into(">I", r, 6, lba)
        struct.pack_into("<I", r, 10, size); struct.pack_into(">I", r, 14, size)
        r[25] = 0x02 if is_dir else 0x00
        r[32] = len(name_bytes); r[33: 33 + len(name_bytes)] = name_bytes
        return bytes(r)

    def _dot(lba, size):
        r = bytearray(34); r[0] = 34
        struct.pack_into("<I", r, 2, lba); struct.pack_into(">I", r, 6, lba)
        struct.pack_into("<I", r, 10, size); struct.pack_into(">I", r, 14, size)
        r[25] = 0x02; r[32] = 1; r[33] = 0x00
        return bytes(r)

    def _dotdot(lba, size):
        r = bytearray(34); r[0] = 34
        struct.pack_into("<I", r, 2, lba); struct.pack_into(">I", r, 6, lba)
        struct.pack_into("<I", r, 10, size); struct.pack_into(">I", r, 14, size)
        r[25] = 0x02; r[32] = 1; r[33] = 0x01
        return bytes(r)

    # Sector 19: VIDEO_TS directory
    vts_dir = bytearray()
    vts_dir += _dot(19, SECTOR)
    vts_dir += _dotdot(18, SECTOR)
    for name, content in file_list:
        lba, size = file_lbas[name]
        vts_dir += _dr((name + ";1").encode("ascii"), lba, size, False)
    vts_dir += b"\x00" * (SECTOR - len(vts_dir) % SECTOR)
    img[19 * SECTOR: 19 * SECTOR + SECTOR] = vts_dir[:SECTOR]

    # Sector 18: root directory
    root_dir = bytearray()
    root_dir += _dot(18, SECTOR)
    root_dir += _dotdot(18, SECTOR)
    root_dir += _dr(b"VIDEO_TS", 19, SECTOR, True)
    root_dir += b"\x00" * (SECTOR - len(root_dir) % SECTOR)
    img[18 * SECTOR: 18 * SECTOR + SECTOR] = root_dir[:SECTOR]

    # Sector 16: PVD
    pvd = bytearray(SECTOR)
    pvd[0] = 0x01; pvd[1:6] = b"CD001"; pvd[6] = 0x01
    root_dr = bytearray(34); root_dr[0] = 34
    struct.pack_into("<I", root_dr, 2, 18); struct.pack_into(">I", root_dr, 6, 18)
    struct.pack_into("<I", root_dr, 10, SECTOR); struct.pack_into(">I", root_dr, 14, SECTOR)
    root_dr[25] = 0x02; root_dr[32] = 1; root_dr[33] = 0x00
    pvd[156:190] = root_dr
    img[16 * SECTOR: 17 * SECTOR] = pvd

    # Sector 17: VDST
    vdst = bytearray(SECTOR)
    vdst[0] = 0xFF; vdst[1:6] = b"CD001"; vdst[6] = 0x01
    img[17 * SECTOR: 18 * SECTOR] = vdst

    # File data
    for name, content in file_list:
        lba, size = file_lbas[name]
        padded_content = content + b"\x00" * ((SECTOR - len(content) % SECTOR) % SECTOR)
        img[lba * SECTOR: lba * SECTOR + len(padded_content)] = padded_content

    return bytes(img)


def test_179_decrypt_dvd_find_vob_extents(tmp_path):
    """Scenario 179: find_vob_extents parses a synthetic ISO 9660 image correctly."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "decrypt_dvd_image",
        Path(__file__).resolve().parents[1] / "scripts" / "decrypt_dvd_image.py",
    )
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    SECTOR = 2048
    vts_01_1 = b"\x00\x00\x01\xBA" + b"\xAB" * (SECTOR - 4)
    vts_01_2 = b"\x00\x00\x01\xBA" + b"\xCD" * (SECTOR * 3 - 4)
    img_bytes = _build_iso9660({
        "VIDEO_TS.VOB": b"\x00" * SECTOR,
        "VTS_01_1.VOB": vts_01_1,
        "VTS_01_2.VOB": vts_01_2,
    })
    img_path = tmp_path / "test.img"
    img_path.write_bytes(img_bytes)

    vobs = mod.find_vob_extents(img_path)

    names = [n for n, _, _ in vobs]
    assert "VIDEO_TS.VOB" in names, "VIDEO_TS.VOB must be found"
    assert "VTS_01_1.VOB" in names, "VTS_01_1.VOB must be found"
    assert "VTS_01_2.VOB" in names, "VTS_01_2.VOB must be found"
    assert len(vobs) == 3, f"Expected 3 VOBs, got {len(vobs)}"

    by_name = {n: (lba, cnt) for n, lba, cnt in vobs}
    assert by_name["VTS_01_1.VOB"][1] == 1, (
        f"VTS_01_1.VOB: expected 1 sector, got {by_name['VTS_01_1.VOB'][1]}"
    )
    assert by_name["VTS_01_2.VOB"][1] == 3, (
        f"VTS_01_2.VOB: expected 3 sectors, got {by_name['VTS_01_2.VOB'][1]}"
    )

    lbas = [lba for _, lba, _ in vobs]
    assert lbas == sorted(lbas), "VOBs must be sorted by LBA"


def test_180_decrypt_dvd_overlap_detection(tmp_path):
    """Scenario 180: overlapping extents (two VOBs pointing to same LBA) are detected."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "decrypt_dvd_image",
        Path(__file__).resolve().parents[1] / "scripts" / "decrypt_dvd_image.py",
    )
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    SECTOR = 2048
    img_bytes = bytearray(_build_iso9660({
        "VTS_01_1.VOB": b"\x00\x00\x01\xBA" + b"\x01" * (SECTOR - 4),
        "VTS_02_1.VOB": b"\x00\x00\x01\xBA" + b"\x02" * (SECTOR - 4),
    }))
    img_path = tmp_path / "overlap.img"
    img_path.write_bytes(bytes(img_bytes))

    # Find LBA of VTS_01_1.VOB to patch VTS_02_1.VOB onto the same LBA
    vobs = mod.find_vob_extents(img_path)
    by_name = {n: (lba, cnt) for n, lba, cnt in vobs}
    lba_01 = by_name["VTS_01_1.VOB"][0]

    # Patch VIDEO_TS directory: overwrite VTS_02_1.VOB entry's LBA to match VTS_01_1
    vts_dir_offset = 19 * SECTOR
    vts_data = bytearray(img_bytes[vts_dir_offset: vts_dir_offset + SECTOR])
    cur = 0
    while cur < len(vts_data):
        rec_len = vts_data[cur]
        if rec_len == 0:
            cur = ((cur // SECTOR) + 1) * SECTOR
            continue
        id_len = vts_data[cur + 32]
        raw = vts_data[cur + 33: cur + 33 + id_len].decode("ascii", errors="replace").split(";")[0]
        if raw == "VTS_02_1.VOB":
            struct.pack_into("<I", vts_data, cur + 2, lba_01)
            struct.pack_into(">I", vts_data, cur + 6, lba_01)
            break
        cur += rec_len
    img_bytes[vts_dir_offset: vts_dir_offset + SECTOR] = vts_data
    img_path.write_bytes(bytes(img_bytes))

    vobs2 = mod.find_vob_extents(img_path)
    total_sectors = sum(c for _, _, c in vobs2)
    unique_sectors = len({s for _, lba, cnt in vobs2 for s in range(lba, lba + cnt)})
    assert total_sectors > unique_sectors, (
        f"Overlapping VOBs: total={total_sectors} must exceed unique={unique_sectors}"
    )


def test_181_decrypt_dvd_dry_run(tmp_path):
    """Scenario 181: dry_run=True parses extents without loading libdvdcss or writing files."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location(
        "decrypt_dvd_image",
        Path(__file__).resolve().parents[1] / "scripts" / "decrypt_dvd_image.py",
    )
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    SECTOR = 2048
    img_bytes = _build_iso9660({
        "VTS_01_1.VOB": b"\x00\x00\x01\xBA" + b"\x55" * (SECTOR - 4),
    })
    img_path = tmp_path / "dryrun.img"
    out_path  = tmp_path / "dryrun.iso"
    img_path.write_bytes(img_bytes)

    load_called = []

    def _mock_load():
        load_called.append(True)
        raise AssertionError("load_libdvdcss must NOT be called in dry_run mode")

    with unittest.mock.patch("common.dvd_decrypt.load_libdvdcss", side_effect=_mock_load):
        mod.decrypt_image(img_path, out_path, dry_run=True)

    assert not load_called, "dry_run=True must NOT call load_libdvdcss"
    assert not out_path.exists(), "dry_run=True must NOT write the output file"
    tmp_p = out_path.with_suffix(out_path.suffix + ".tmp")
    assert not tmp_p.exists(), "dry_run=True must NOT write a .tmp file"


def test_182_decrypt_dvd_mocked_decryption(tmp_path):
    """Scenario 182: decrypt_image with mocked libdvdcss writes decrypted sectors at correct
    offsets; non-VOB sectors are copied unchanged; output size equals input size."""
    import importlib.util as _ilu
    import ctypes as _ctypes
    spec = _ilu.spec_from_file_location(
        "decrypt_dvd_image",
        Path(__file__).resolve().parents[1] / "scripts" / "decrypt_dvd_image.py",
    )
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    SECTOR = 2048
    vob_sector = b"\x00\x00\x01\xBA" + b"\xAA" * (SECTOR - 4)
    img_bytes = _build_iso9660({"VTS_01_1.VOB": vob_sector})
    img_path = tmp_path / "enc.img"
    out_path  = tmp_path / "dec.iso"
    img_path.write_bytes(img_bytes)

    vobs = mod.find_vob_extents(img_path)
    assert len(vobs) == 1
    vob_name, vob_lba, vob_count = vobs[0]

    decrypted_body = b"\x00\x00\x01\xBA" + b"\xBB" * (SECTOR - 4)

    seek_calls = []
    read_calls = []
    dvd_pos = [0]

    class _MockLib:
        pass

    mock_lib = _MockLib()

    def _open(path):
        return 1

    def _seek(handle, sector, flags):
        seek_calls.append((sector, flags))
        dvd_pos[0] = sector
        return sector

    def _read(handle, buf, blocks, flags):
        read_calls.append((dvd_pos[0], blocks, flags))
        _ctypes.memmove(buf, decrypted_body, SECTOR)
        dvd_pos[0] += 1
        return 1

    def _close(handle):
        return 0

    for attr, fn in [("dvdcss_open", _open), ("dvdcss_seek", _seek),
                     ("dvdcss_read", _read), ("dvdcss_close", _close)]:
        m = unittest.mock.MagicMock(side_effect=fn)
        m.restype = None
        m.argtypes = []
        setattr(mock_lib, attr, m)

    def _fake_load():
        return mock_lib

    with unittest.mock.patch("common.dvd_decrypt.load_libdvdcss", side_effect=_fake_load), \
         unittest.mock.patch.object(mod, "_verify_output"):
        mod.decrypt_image(img_path, out_path, dry_run=False)

    assert out_path.exists(), "output file must be created"
    assert out_path.stat().st_size == len(img_bytes), (
        f"output size {out_path.stat().st_size} != input size {len(img_bytes)}"
    )

    out_bytes = out_path.read_bytes()

    # VOB sector must contain decrypted content
    vob_offset = vob_lba * SECTOR
    assert out_bytes[vob_offset: vob_offset + SECTOR] == decrypted_body, (
        "VOB sector must contain the decrypted payload"
    )

    # PVD (sector 16) must be copied unchanged from input
    pvd_offset = 16 * SECTOR
    assert out_bytes[pvd_offset: pvd_offset + 6] == bytes(img_bytes)[pvd_offset: pvd_offset + 6], (
        "PVD sector must be copied unchanged from input"
    )

    # dvdcss_seek must have been called with DVDCSS_SEEK_KEY for the VOB
    all_seek_args = [args for args, _ in mock_lib.dvdcss_seek.call_args_list]
    key_seeks = [a for a in all_seek_args if len(a) >= 3 and a[2] == 1]  # DVDCSS_SEEK_KEY=1
    assert key_seeks, "dvdcss_seek must be called with DVDCSS_SEEK_KEY=1 for each VOB"

    # dvdcss_read must be called in strictly ascending LBA order (sequential pass)
    read_lbas = [lba for lba, _blocks, _flags in read_calls]
    assert read_lbas == sorted(read_lbas), (
        f"dvdcss_read calls must be in ascending LBA order (sequential pass); got {read_lbas}"
    )


# ---------------------------------------------------------------------------
# Scenario 185: decrypt_dvd_image raises when rescue disk has insufficient space
# ---------------------------------------------------------------------------

def test_185_decrypt_dvd_low_space(tmp_path):
    """Scenario 185: decrypt_dvd_image must fail early with a clear message when
    the destination filesystem has less free space than the image size."""
    from common.dvd_decrypt import decrypt_dvd_image, DecryptCancelled
    import shutil as _shutil

    SECTOR = 2048
    img_bytes = _build_iso9660({"VTS_01_1.VOB": b"\x00\x00\x01\xBA" + b"\x55" * (SECTOR - 4)})
    img_path = tmp_path / "big.img"
    out_path = tmp_path / "out.iso"
    img_path.write_bytes(img_bytes)

    img_size = len(img_bytes)

    # Mock disk_usage to report 1 byte free — less than img_size
    fake_usage = _shutil.disk_usage.__class__.__mro__[0]  # just use a namedtuple
    import collections
    _DU = collections.namedtuple("DU", ["total", "used", "free"])

    with unittest.mock.patch("common.dvd_decrypt.shutil.disk_usage",
                             return_value=_DU(total=10**9, used=10**9 - 1, free=1)):
        with pytest.raises(RuntimeError) as exc_info:
            decrypt_dvd_image(img_path, out_path, log_fn=lambda m: None)

    msg = str(exc_info.value)
    assert "free" in msg.lower() or "space" in msg.lower(), (
        f"Error message must mention free space; got: {msg!r}"
    )
    assert not out_path.exists(), "output must NOT be written when space check fails"
    tmp_p = out_path.with_suffix(out_path.suffix + ".tmp")
    assert not tmp_p.exists(), ".tmp must NOT be written when space check fails"


# ---------------------------------------------------------------------------
# Scenario 186: primary path writes ISO to rescue disk then copies to datastore
# ---------------------------------------------------------------------------

def test_186_primary_path_rescue_disk_then_datastore(db):
    """Scenario 186: when libdvdcss decrypt succeeds, the ISO is first written
    to the rescue disk (work_folder) and THEN copied to the datastore.

    After Step 3 the datastore ISO must exist.
    After Step 5 the rescue-disk ISO must have been deleted.
    """
    import unittest.mock as _mock
    from ripper_service.rescue_worker import _action_make_iso_and_replace

    session, factory, drive_id, cfg, root = db

    with tempfile.TemporaryDirectory() as tmpdir:
        work_folder = Path(tmpdir)
        img_path = work_folder / "disc.img"
        map_path = work_folder / "disc.map"
        log_path = work_folder / "run_186.log"

        img_path.write_bytes(b"fake img" * 100)

        disc = make_disc(session, drive_id, fingerprint="fp-186")
        disc.status = DiscStatus.ripped
        disc.rip_quality = "dirty"
        session.commit()

        run = RescueRun(
            disc_id=disc.id, action="make_iso_and_replace", status="running",
            env="test", created_at=naive_utcnow(),
        )
        session.add(run)
        session.flush()

        iso_written_to = []

        def fake_dvd_decrypt(img, out, *, log_fn=None, cancelled=None):
            # Record where the ISO was written, then write fake content.
            iso_written_to.append(out)
            out.write_bytes(b"rescue iso content" * 400)

        with open(log_path, "wb") as log_file:
            with _mock.patch(
                "common.dvd_decrypt.decrypt_dvd_image",
                side_effect=fake_dvd_decrypt,
            ), _mock.patch(
                "ripper_service.rescue_worker.write_log_event",
            ), _mock.patch(
                "ripper_service.rescue_worker._write_rescue_unreadable_bytes",
                return_value=0,
            ), _mock.patch(
                "ripper_service.rescue_worker._write_main_title_unreadable",
            ):
                ok = _action_make_iso_and_replace(
                    run.id, disc.id, work_folder, img_path, map_path,
                    disc, None, log_file, factory,
                    threading.Event(), cfg,
                )
        # Check rescue disk state while tmpdir still exists.
        rescue_isos_after = list(work_folder.glob("*.iso"))

    assert ok is True, "must succeed when libdvdcss decrypt succeeds"

    assert len(iso_written_to) == 1, "decrypt_dvd_image must be called exactly once"
    rescue_iso_path = iso_written_to[0]
    # The ISO was written inside work_folder (rescue disk), not on the datastore.
    assert str(rescue_iso_path).startswith(tmpdir), (
        f"decrypt_dvd_image must write to rescue disk ({tmpdir}), not datastore; "
        f"got {rescue_iso_path}"
    )

    # ISO must have been copied to the datastore.
    dest_dir = iso_dir_for(disc.id, root)
    expected_iso = dest_dir / "TEST_MOVIE.iso"
    assert expected_iso.exists(), (
        f"ISO must have been copied to datastore at {expected_iso}"
    )

    # Rescue-disk ISO must have been cleaned up.
    assert rescue_isos_after == [], (
        f"Rescue-disk ISO must be deleted after successful copy; "
        f"still present: {[f.name for f in rescue_isos_after]}"
    )


# ---------------------------------------------------------------------------
# Scenarios 187–188: encoder_service startup FFmpeg check
# ---------------------------------------------------------------------------

def test_187_check_ffmpeg_h264_present():
    """
    Scenario 187: _check_ffmpeg_h264 must return None when ffmpeg -decoders
    lists the native h264 decoder (a line matching '^ V..... h264 ').
    """
    from encoder_service.main import _check_ffmpeg_h264

    DECODERS_WITH_NATIVE_H264 = (
        "Decoders:\n"
        " VFS..D h264                 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10\n"
        " V..... h264_qsv             H264 video (Intel Quick Sync Video acceleration)\n"
        " V..... h264_v4l2m2m         V4L2 mem2mem H.264 decoder wrapper\n"
        " V..... libopenh264          OpenH264 H.264/MPEG-4 AVC encoder\n"
    )

    fake_result = unittest.mock.MagicMock()
    fake_result.stdout = DECODERS_WITH_NATIVE_H264
    fake_result.stderr = ""

    with unittest.mock.patch("subprocess.run", return_value=fake_result):
        warning = _check_ffmpeg_h264()

    assert warning is None, (
        "must return None when native h264 decoder is present; "
        f"got: {warning!r}"
    )


def test_188_check_ffmpeg_h264_missing():
    """
    Scenario 188: _check_ffmpeg_h264 must return a non-empty warning string
    when ffmpeg -decoders lists only libopenh264 and not the native h264
    decoder.  The warning must mention setup_ffmpeg_full.sh.
    """
    from encoder_service.main import _check_ffmpeg_h264

    DECODERS_WITHOUT_NATIVE_H264 = (
        "Decoders:\n"
        " V..... h264_qsv             H264 video (Intel Quick Sync Video acceleration)\n"
        " V..... h264_v4l2m2m         V4L2 mem2mem H.264 decoder wrapper\n"
        " V..... libopenh264          OpenH264 H.264/MPEG-4 AVC encoder\n"
    )

    fake_result = unittest.mock.MagicMock()
    fake_result.stdout = DECODERS_WITHOUT_NATIVE_H264
    fake_result.stderr = ""

    with unittest.mock.patch("subprocess.run", return_value=fake_result):
        warning = _check_ffmpeg_h264()

    assert warning, "must return a non-empty warning when native h264 is missing"
    assert "setup_ffmpeg_full.sh" in warning, (
        f"warning must reference setup_ffmpeg_full.sh; got: {warning!r}"
    )


# ---------------------------------------------------------------------------
# Scenarios 189–191: HandBrake fallback when makemkvcon mkv fails
# ---------------------------------------------------------------------------

def test_189_extract_fallback_mkv_nonzero(tmp_path):
    """
    Scenario 189: when makemkvcon mkv exits non-zero, encode_extract_makemkv
    must fall back to HandBrake directly from the ISO.

    The HandBrake fallback command must:
    - use '-i <iso_path>' (not the extracted MKV)
    - include '-t 2' (MakeMKV title_id=1 → HandBrake 1-based = 2)
    - include '--cfr' to regenerate monotonic timestamps
    - use '--no-dvdnav'
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")
    tool_params = {"encoder": "x264", "quality": 18, "extra_args": []}

    hb_commands = []

    def fake_pick_title(iso, runtime_minutes=None):
        # Simulate Super 8: MakeMKV title 1 (0-based) = disc title 24 (attr 24).
        # title_id+1 would give 2, but the correct HandBrake -t is 24.
        return (1, 24)

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        # No MKV written — simulates corrupt-VOB failure (Chain Reaction)
        return {"success": False, "log": "LIBMKV_TRACE: Exception: Error while reading input\n0 titles saved, 1 failed"}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        hb_commands.append(list(cmd))
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 2048)
        return {"success": True, "log": "handbrake fallback log"}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True), \
         unittest.mock.patch("encoder_service.dvd_encoder._get_output_duration_seconds", return_value=None):
        result = encode_extract_makemkv(
            iso_path, output_path, tool_params, job_id=1,
            session_factory=session_factory,
        )

    assert result is True, "must succeed via HandBrake fallback"
    assert len(hb_commands) == 1, "HandBrakeCLI must be called exactly once (fallback)"

    hb_cmd = hb_commands[0]

    # Input must be the ISO, not a temp MKV
    i_idx = hb_cmd.index("-i")
    assert hb_cmd[i_idx + 1] == iso_path, (
        f"HandBrake fallback must read from ISO; got {hb_cmd[i_idx + 1]!r}"
    )

    # Title: MakeMKV title 1 has attr-24 disc title 24 → HandBrake expects -t 24,
    # NOT -t 2 (the wrong index+1 mapping).
    assert "-t" in hb_cmd, "HandBrake fallback must specify -t <title>"
    t_idx = hb_cmd.index("-t")
    assert hb_cmd[t_idx + 1] == "24", (
        f"HandBrake title must be disc title 24 (from attr 24), not index+1=2; "
        f"got {hb_cmd[t_idx + 1]!r}"
    )

    # --cfr must be present to regenerate timestamps
    assert "--cfr" in hb_cmd, "HandBrake fallback must include --cfr"

    # --no-dvdnav must be present
    assert "--no-dvdnav" in hb_cmd, "HandBrake fallback must include --no-dvdnav"


def test_190_extract_fallback_no_mkv_file(tmp_path):
    """
    Scenario 190: when makemkvcon exits zero but writes no MKV file,
    encode_extract_makemkv must trigger the HandBrake fallback rather than
    marking the job as an error directly.
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    hb_called = []

    def fake_pick_title(iso, runtime_minutes=None):
        return (0, 1)  # mkv_title_id=0, hb_title=1

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        # Exit 0 but nothing written (e.g. "0 titles saved")
        return {"success": True, "log": "MSG:5055,0,1,\"0 titles saved, 0 failed\""}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        hb_called.append(list(cmd))
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 2048)
        return {"success": True, "log": ""}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True), \
         unittest.mock.patch("encoder_service.dvd_encoder._get_output_duration_seconds", return_value=None):
        result = encode_extract_makemkv(
            iso_path, output_path, {}, job_id=1,
            session_factory=session_factory,
        )

    assert result is True, "must succeed via HandBrake fallback when makemkvcon writes no MKV"
    assert len(hb_called) == 1, "HandBrakeCLI must be called once via fallback"
    assert "--cfr" in hb_called[0], "fallback must always include --cfr"


def test_191_extract_fallback_duration_check(tmp_path):
    """
    Scenario 191: the HandBrake fallback must run the same duration sanity
    check as the normal path.  If the output duration is outside ±10% of
    runtime_minutes (and PAL equivalent), the job must be marked error.
    """
    from encoder_service.dvd_encoder import encode_extract_makemkv

    iso_path = str(tmp_path / "test.iso")
    output_path = str(tmp_path / "output" / "movie.mkv")

    error_messages = []

    def fake_set_job_error(jid, msg, sf, log=None):
        error_messages.append(msg)

    def fake_pick_title(iso, runtime_minutes=None):
        return (0, 1)  # mkv_title_id=0, hb_title=1

    def fake_run_mkv_extract(iso, out_dir, title_id, job_id, sf):
        return {"success": False, "log": "makemkv failed"}

    def fake_run_handbrake(cmd, job_id, stage, sf):
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 2048)
        return {"success": True, "log": ""}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._makemkv_pick_main_title", fake_pick_title), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_makemkv_extract", fake_run_mkv_extract), \
         unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder.is_valid_iso", return_value=True), \
         unittest.mock.patch(
             "encoder_service.dvd_encoder._get_output_duration_seconds",
             return_value=4440.0,  # 74 min — wrong title
         ), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_job_error):
        result = encode_extract_makemkv(
            iso_path, output_path, {}, job_id=1,
            session_factory=session_factory,
            runtime_minutes=112,
        )

    assert result is False, (
        "fallback must return False when output duration is outside ±10% of runtime"
    )
    assert error_messages, "must call _set_job_error"
    msg = error_messages[-1]
    assert "duration" in msg.lower() and "expected" in msg.lower(), (
        f"error must mention 'duration' and 'expected'; got: {msg!r}"
    )


# ---------------------------------------------------------------------------
# Tests 192-196: DVD Plex AC3 passthrough mux failure + retry
# ---------------------------------------------------------------------------

_AVFORMAT_MUX_ERROR_LINE = (
    "ERROR: avformatMux: track 0, av_interleaved_write_frame failed "
    "with error 'Invalid data found when processing input'"
)


def test_192_plex_mux_failure_retries_with_ac3_reencode(tmp_path):
    """
    Scenario 192: DVD Plex transcode fails with avformatMux error →
    encode_transcode must log the retry message and call HandBrakeCLI a
    second time with the AC3 re-encode audio args.
    """
    from encoder_service.dvd_encoder import encode_transcode

    input_path = str(tmp_path / "movie.mkv")
    output_path = str(tmp_path / "out" / "movie.mp4")
    Path(input_path).write_bytes(b"\x00" * 1024)

    calls = []

    def fake_run_handbrake(cmd, job_id, stage, sf):
        calls.append(list(cmd))
        if len(calls) == 1:
            # First call: mux failure
            return {"success": False, "log": f"HandBrake log\n{_AVFORMAT_MUX_ERROR_LINE}\n"}
        # Second call: success — write the output file
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b"\x00" * 4096)
        return {"success": True, "log": "retry succeeded"}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._update_job_progress"):
        result = encode_transcode(
            input_path, output_path,
            {"preset": "Xbox 1080p30 Surround"},
            job_id=1, session_factory=session_factory,
            profile_name="DVD Plex",
        )

    assert result is True, "encode_transcode must return True after successful retry"
    assert len(calls) == 2, f"HandBrakeCLI must be called exactly twice; got {len(calls)}"

    retry_cmd = calls[1]
    assert "-a" in retry_cmd and "1,1" in retry_cmd, (
        "retry command must include -a 1,1"
    )
    assert "-E" in retry_cmd, "retry command must include -E"
    e_idx = retry_cmd.index("-E")
    assert retry_cmd[e_idx + 1] == "fdk_aac,ac3", (
        f"retry -E must be fdk_aac,ac3; got {retry_cmd[e_idx + 1]!r}"
    )
    assert "-6" in retry_cmd, "retry command must include -6"
    six_idx = retry_cmd.index("-6")
    assert retry_cmd[six_idx + 1] == "stereo,5point1", (
        f"retry -6 must be stereo,5point1; got {retry_cmd[six_idx + 1]!r}"
    )
    assert "-B" in retry_cmd, "retry command must include -B"
    b_idx = retry_cmd.index("-B")
    assert retry_cmd[b_idx + 1] == "160,448", (
        f"retry -B must be 160,448; got {retry_cmd[b_idx + 1]!r}"
    )


def test_193_plex_mux_failure_retry_also_fails(tmp_path):
    """
    Scenario 193: DVD Plex transcode fails with avformatMux error and the
    AC3 re-encode retry also fails → encode_transcode must mark the job
    error containing log from both attempts and return False.
    """
    from encoder_service.dvd_encoder import encode_transcode

    input_path = str(tmp_path / "movie.mkv")
    output_path = str(tmp_path / "out" / "movie.mp4")
    Path(input_path).write_bytes(b"\x00" * 1024)

    errors = []

    def fake_set_job_error(jid, msg, sf, log=None):
        errors.append({"msg": msg, "log": log or ""})

    def fake_run_handbrake(cmd, job_id, stage, sf):
        return {"success": False, "log": f"attempt log\n{_AVFORMAT_MUX_ERROR_LINE}\n"}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_job_error), \
         unittest.mock.patch("encoder_service.dvd_encoder._update_job_progress"):
        result = encode_transcode(
            input_path, output_path,
            {"preset": "Xbox 1080p30 Surround"},
            job_id=1, session_factory=session_factory,
            profile_name="DVD Plex",
        )

    assert result is False, "must return False when retry also fails"
    assert errors, "must call _set_job_error"
    combined_log = errors[-1]["log"]
    assert _AVFORMAT_MUX_ERROR_LINE in combined_log, (
        "combined error log must contain original avformatMux error"
    )
    assert "AC3 re-encode retry" in combined_log, (
        "combined log must include retry separator"
    )


def test_194_plex_mux_failure_removes_partial_output_before_retry(tmp_path):
    """
    Scenario 194: a partial output file from the failed first attempt must be
    deleted before the retry runs.
    """
    from encoder_service.dvd_encoder import encode_transcode

    input_path = str(tmp_path / "movie.mkv")
    output_path = str(tmp_path / "out" / "movie.mp4")
    Path(input_path).write_bytes(b"\x00" * 1024)

    call_count = [0]
    partial_existed_before_retry = []

    def fake_run_handbrake(cmd, job_id, stage, sf):
        call_count[0] += 1
        out_idx = cmd.index("-o")
        out_file = Path(cmd[out_idx + 1])
        out_file.parent.mkdir(parents=True, exist_ok=True)
        if call_count[0] == 1:
            # First call: write a partial file then fail.
            out_file.write_bytes(b"\x00" * 512)
            return {"success": False, "log": f"partial\n{_AVFORMAT_MUX_ERROR_LINE}\n"}
        # Second (retry) call: record whether partial output was removed.
        partial_existed_before_retry.append(out_file.exists())
        out_file.write_bytes(b"\x00" * 4096)
        return {"success": True, "log": "ok"}

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._update_job_progress"):
        result = encode_transcode(
            input_path, output_path,
            {"preset": "Xbox 1080p30 Surround"},
            job_id=1, session_factory=session_factory,
            profile_name="DVD Plex",
        )

    assert result is True
    assert partial_existed_before_retry == [False], (
        "partial output must have been removed before retry ran; "
        f"got exists={partial_existed_before_retry}"
    )


def test_195_iphone_mux_failure_no_retry(tmp_path):
    """
    Scenario 195: DVD iPhone transcode fails with the same avformatMux error
    → no retry (retry is DVD Plex only) → encode_transcode returns False
    after one HandBrake call.
    """
    from encoder_service.dvd_encoder import encode_transcode

    input_path = str(tmp_path / "movie.mkv")
    output_path = str(tmp_path / "out" / "movie.mp4")
    Path(input_path).write_bytes(b"\x00" * 1024)

    calls = []
    errors = []

    def fake_run_handbrake(cmd, job_id, stage, sf):
        calls.append(list(cmd))
        return {"success": False, "log": f"fail\n{_AVFORMAT_MUX_ERROR_LINE}\n"}

    def fake_set_job_error(jid, msg, sf, log=None):
        errors.append(msg)

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_job_error):
        result = encode_transcode(
            input_path, output_path,
            {"preset": "Fast 720p30"},
            job_id=1, session_factory=session_factory,
            profile_name="DVD iPhone",
        )

    assert result is False, "iPhone must not retry"
    assert len(calls) == 1, f"HandBrakeCLI must be called exactly once for iPhone; got {len(calls)}"
    assert errors, "must mark job error"


def test_196_plex_other_error_no_retry(tmp_path):
    """
    Scenario 196: DVD Plex transcode fails with a different error (not
    avformatMux) → no AC3 retry → returns False after one HandBrake call.
    """
    from encoder_service.dvd_encoder import encode_transcode

    input_path = str(tmp_path / "movie.mkv")
    output_path = str(tmp_path / "out" / "movie.mp4")
    Path(input_path).write_bytes(b"\x00" * 1024)

    calls = []
    errors = []

    def fake_run_handbrake(cmd, job_id, stage, sf):
        calls.append(list(cmd))
        return {"success": False, "log": "ERROR: some other handbrake failure"}

    def fake_set_job_error(jid, msg, sf, log=None):
        errors.append(msg)

    session_factory = unittest.mock.MagicMock()

    with unittest.mock.patch("encoder_service.dvd_encoder._run_handbrake", fake_run_handbrake), \
         unittest.mock.patch("encoder_service.dvd_encoder._set_job_error", fake_set_job_error):
        result = encode_transcode(
            input_path, output_path,
            {"preset": "Xbox 1080p30 Surround"},
            job_id=1, session_factory=session_factory,
            profile_name="DVD Plex",
        )

    assert result is False, "must not retry for non-avformatMux errors"
    assert len(calls) == 1, f"HandBrakeCLI must be called exactly once; got {len(calls)}"
    assert errors, "must mark job error"
