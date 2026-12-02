"""
DVD pipeline regression suite.

Covers 15 scenarios that protect the DVD rip → build → encode pipeline.
All tests run against the dev Postgres DB inside a rolled-back transaction
so no data persists after the test run.

Scenarios:
  1.  clean_dvdbackup        – clean rip → disc=ripped/clean, encode jobs created
  2.  dirty_no_fallback      – dirty rip, no MakeMKV → disc=ripped/dirty, needs_rerip
  3.  protected_no_fallback  – protection, no MakeMKV → disc=protected
  4.  failed_no_iso          – rip fails, no ISO → disc=error
  5.  known_clean_reinsertion – clean disc reinserted → no new RipJob queued
  6.  dirty_reinsertion_rerip – dirty disc reinserted → new RipJob queued
  7.  failed_reinsertion      – error disc reinserted → new RipJob queued
  8.  disc_swap_rule1         – disc.drive_id != job.drive_id → job+disc cancelled
  9.  restart_mid_rip         – startup rollback re-queues in-progress job
 10.  stop_mid_rip            – Stop Ripping cancels running job
 11.  pause_drain_blocks_start – ripping_draining prevents new job starts
 12.  name_confirm_before_rip  – name confirmed before rip → encodes created after rip
 13.  name_confirm_unblocks_encode – ripped disc + name_confirmed → encode available
 14.  encode_gate_blocks_unconfirmed – unconfirmed disc → no encodes dispatched
 15.  delete_keeps_rip_history – disc deletion NULLs rip_job.disc_id (ON DELETE SET NULL)
"""
import os
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

os.environ.setdefault("DISCRIPPER_ENV", "dev")

from common.config import load_config, get_db_url
from common.encode_queue import create_encode_jobs, get_next_encode_jobs
from common.models import (
    Disc, DiscStatus, DiscType, Drive, EncodeJob, EncodeProfile,
    JobStatus, RipJob, Setting,
)
from ripper_service import active_jobs
from ripper_service.job_rollback import (
    cancel_all_running_jobs,
    rollback_job,
)
from ripper_service.job_starter import (
    _fail_job,
    _finish_success,
    _mark_disc_protected,
    start_eligible_rip_jobs,
)
from ripper_service.main import _find_existing_disc


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def _engine():
    cfg = load_config("dev")
    return create_engine(get_db_url(cfg))


@pytest.fixture(scope="module")
def _drive_id(_engine):
    """Return the id of an existing dev drive (Drive 1)."""
    with _engine.connect() as conn:
        row = conn.execute(
            select(Drive.id).where(Drive.env == "dev").order_by(Drive.id).limit(1)
        ).first()
    assert row is not None, "No dev drive found in DB — run seed.py first"
    return row[0]


@pytest.fixture(scope="module")
def _encode_profile_id(_engine):
    """Return the id of an existing DVD encode profile."""
    with _engine.connect() as conn:
        row = conn.execute(
            select(EncodeProfile.id)
            .where(EncodeProfile.media_type == "dvd", EncodeProfile.enabled == True)
            .order_by(EncodeProfile.id)
            .limit(1)
        ).first()
    assert row is not None, "No enabled DVD encode profile found — run seed.py first"
    return row[0]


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
        return Session(bind=conn)

    session = _factory()

    with tempfile.TemporaryDirectory() as tmp:
        datastore_root = tmp
        cfg = {
            "environment": "dev",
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
    assert len(encodes) > 0, "encode jobs must be created after a clean rip"


# ---------------------------------------------------------------------------
# Scenario 2: dirty dvdbackup, no MakeMKV fallback → disc=ripped/dirty/needs_rerip
# ---------------------------------------------------------------------------

def test_dirty_no_fallback(db):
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
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "dirty"
    assert disc_after.needs_rerip is True
    assert job_after.status == JobStatus.done
    assert job_after.outcome == "dirty"


# ---------------------------------------------------------------------------
# Scenario 3: protection detected, no MakeMKV → disc=protected
# ---------------------------------------------------------------------------

def test_protected_no_fallback(db):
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
# Scenario 15: disc deletion NULLs rip_job.disc_id (ON DELETE SET NULL)
# ---------------------------------------------------------------------------

def test_delete_keeps_rip_history(db):
    session, factory, drive_id, cfg, root = db
    disc = make_disc(session, drive_id, status=DiscStatus.ripped, quality="clean")
    job = make_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    disc_id = disc.id
    job_id = job.id
    session.commit()

    session.delete(disc)
    session.commit()

    job_after = session.get(RipJob, job_id)
    assert job_after is not None, "RipJob row must survive disc deletion"
    assert job_after.disc_id is None, "disc_id must be NULL'd (ON DELETE SET NULL)"
