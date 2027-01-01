"""
CD pipeline regression suite.

Covers the CD rip → encode pipeline per docs/RIP_WORKFLOW_SPEC.md §CD rip workflow.
All tests run against the dev Postgres DB inside a rolled-back transaction.

Scenarios:
  1.  new_disc_via_fingerprint              – _find_existing_disc returns nothing for unknown CD
  2.  clean_reinsertion_ignored             – clean CD, would_rerip=False
  3.  all_tracks_good_disc_clean            – _finish_cd_job: all good → disc=ripped/clean, encodes created
  4.  one_imperfect_track_disc_dirty        – _finish_cd_job: 1 imperfect → disc=ripped/dirty/needs_rerip
  5.  disc_swap_rule1_cancelled             – Rule 1: CD disc ejected before job starts → cancelled
  6.  restart_mid_rip_requeues              – startup rollback re-queues ripping CD (disc still in drive)
  7.  stop_mid_rip_cancelled                – Stop Ripping cancels running CD job
  8.  pause_drain_blocks_start              – ripping_draining prevents CD job start
  9.  encode_gate_blocks_unconfirmed        – unconfirmed CD disc → no encodes dispatched
 10.  encode_name_lock_unblocks             – name confirmed → CD encodes available from queue
 11.  name_lock_server_409                  – PATCH temp-name on locked CD → 409
 12.  keep_best_improved                    – _record_track_result: imperfect→good → quality updated
 13.  outcome_computed_over_all_tracks      – _finish_cd_job: outcome considers pre-existing good tracks
 14.  rerip_good_track_encode_untouched     – selective ripped_track_numbers leaves good track's encodes intact
 15.  temp_name_confirm_while_ripping       – PATCH temp-name while ripping → 200, name_confirmed=True
 ── xfail ──────────────────────────────────────────────────────────────────────
 16.  dirty_reinsertion_auto_queues         – dirty CD reinsertion must auto-queue new RipJob    [Step B]
 17.  error_reinsertion_auto_queues         – error CD reinsertion must auto-queue new RipJob    [Step B]
 18.  cancelled_reinsertion_auto_queues     – cancelled CD reinsertion must auto-queue           [Step B]
 19.  all_tracks_failed_disc_error          – _finish_cd_job: all failed → disc=error            [Step C]
 20.  track_hard_fail_no_abort              – hard track failure must not abort disc              [Step C]
 21.  identifying_not_set                   – _finish_cd_job no temp_name → ripped, never identifying [Step E]
 22.  keep_best_no_improvement              – _record_track_result: imperfect→failed keeps imperfect  [Step D]
 23.  rerip_only_improved_tracks_superseded – only quality-improved tracks get superseded encodes      [Step D]
 24.  per_track_wav_deleted_after_flac      – per-track WAV deleted once that track's FLAC is done    [Step G]
 25.  failed_to_imperfect_gets_fresh_encodes – failed→imperfect improvement supersedes stale encodes  [Step D fix]
 26.  eject_failed_cd_stays_error          – failed CD re-queued by restart; eject keeps error status
 27.  eject_clean_cd_stays_ripped          – clean CD re-queued by restart; eject keeps ripped/clean status
 28.  cd_rerip_fail_with_usable_tracks     – CD job aborts; some tracks already good → disc=ripped
"""
import os
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from common.encode_queue import create_encode_jobs, get_next_encode_jobs
from common.models import (
    CDTrack, Disc, DiscStatus, DiscType, Drive, EncodeJob, EncodeProfile,
    JobStatus, RipJob, RipQuality, Setting,
)
from ripper_service.job_rollback import cancel_all_running_jobs, rollback_job
from ripper_service.job_starter import (
    _NEEDS_RIP_TRACK_QUALITIES,
    _fail_cd_job,
    _finish_cd_job,
    _record_track_result,
    _run_cd_job_inner,
    start_eligible_rip_jobs,
    _repair_stuck_ripping_discs,
)
from ripper_service.main import _cancel_queued_jobs_for_disc, _find_existing_disc, _handle_cd_reinsertion
from api.app import create_app as _create_flask_app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db(_engine, _drive_id):
    """Rolled-back transaction fixture. Yields (session, factory, drive_id, cfg, root)."""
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
    # data from a prior test session that was not fully cleaned up).  See the
    # identical comment in test_dvd_regression.py:db for the full rationale.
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
        cfg = {
            "environment": "test",
            "storage": {
                "datastore_root": tmp,
                "scratch_dir": str(Path(tmp) / "scratch"),
                "cd_store": "cd_store",
                "dvd_store": "dvd_store",
            },
        }
        yield session, _factory, _drive_id, cfg, tmp

    session.close()
    trans.rollback()
    conn.close()


@pytest.fixture
def flask_client(db):
    session, factory, drive_id, cfg, root = db
    app = _create_flask_app("dev")
    app.config["TESTING"] = True
    app.config["DB_SESSION"] = factory
    app.config["DISCRIPPER_CFG"] = cfg
    return app.test_client(), session, factory, drive_id, cfg, root


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_cd_disc(session, drive_id, *, status=DiscStatus.queued, quality=None,
                 fingerprint=None, temp_name=None, name_confirmed=False,
                 tracks=2, raw_path=None, needs_rerip=False):
    disc = Disc(
        type=DiscType.cd,
        status=status,
        drive_id=drive_id,
        disc_fingerprint=fingerprint or f"cd-fp-{id(session)}-{os.urandom(4).hex()}",
        temp_name=temp_name,
        name_confirmed=name_confirmed,
        rip_quality=quality,
        raw_path=raw_path,
        needs_rerip=needs_rerip,
    )
    session.add(disc)
    session.flush()
    for n in range(1, tracks + 1):
        session.add(CDTrack(disc_id=disc.id, track_number=n, duration_seconds=200.0))
    session.flush()
    return disc


def make_cd_rip_job(session, disc_id, drive_id, *, status=JobStatus.queued):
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


def cd_raw_dir(disc_id, root):
    return Path(root) / "cd_store" / "raw" / str(disc_id)


# ---------------------------------------------------------------------------
# Scenario 1: unknown fingerprint → no existing disc found
# ---------------------------------------------------------------------------

def test_cd_new_disc_via_fingerprint(db):
    session, factory, drive_id, cfg, root = db
    active, completed = _find_existing_disc(session, "cd-fp-brand-new-01")
    assert active is None
    assert completed is None


# ---------------------------------------------------------------------------
# Scenario 2: clean CD reinsertion → would_rerip=False (no new job)
# ---------------------------------------------------------------------------

def test_cd_clean_reinsertion_ignored(db):
    session, factory, drive_id, cfg, root = db
    fp = "cd-fp-clean-reins-02"
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        fingerprint=fp)
    session.commit()

    _active, completed = _find_existing_disc(session, fp)
    assert completed is not None

    would_rerip = (
        completed.status in (DiscStatus.error, DiscStatus.cancelled)
        or completed.rip_quality == "dirty"
    )
    assert would_rerip is False, "clean CD must NOT trigger a new rip on reinsertion"


# ---------------------------------------------------------------------------
# Scenario 3: all tracks good → disc=ripped/clean, encodes created
# ---------------------------------------------------------------------------

def test_cd_all_tracks_good_disc_clean(db, _cd_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping,
                        temp_name="Test Album", name_confirmed=True)
    for t in disc.tracks:
        t.rip_quality = RipQuality.good
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_cd_job(job.id, "Drive 1", disc.id, factory, cfg=cfg)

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
    assert len(encodes) > 0, "encode jobs must be created after a clean CD rip"


# ---------------------------------------------------------------------------
# Scenario 4: one imperfect track → disc=ripped/dirty/needs_rerip
# ---------------------------------------------------------------------------

def test_cd_one_imperfect_track_disc_dirty(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping, temp_name="Test Album")
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[1].rip_quality = RipQuality.good
    disc.rip_quality = "dirty"
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_cd_job(job.id, "Drive 1", disc.id, factory, cfg=cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.ripped
    assert disc_after.rip_quality == "dirty"
    assert disc_after.needs_rerip is True
    assert job_after.outcome == "dirty"


# ---------------------------------------------------------------------------
# Scenario 5: Rule 1 (CD) — disc ejected before job starts → cancelled
# ---------------------------------------------------------------------------

def test_cd_disc_swap_rule1_cancelled(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, None)   # drive_id=None simulates ejection
    job = make_cd_rip_job(session, disc.id, drive_id)
    set_setting(session, "ripping_enabled", "true")
    session.commit()

    start_eligible_rip_jobs(session, cfg, factory)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert job_after.status == JobStatus.cancelled
    assert job_after.outcome == "cancelled"
    assert disc_after.status == DiscStatus.cancelled


# ---------------------------------------------------------------------------
# Scenario 6: restart mid-rip → rollback re-queues (disc still in drive)
# ---------------------------------------------------------------------------

def test_cd_restart_mid_rip_requeues(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping)
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # job has no live thread → rollback treats it as stale; disc in drive → re-queued
    rollback_job(session, job, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert job_after.status == JobStatus.queued
    assert disc_after.status == DiscStatus.queued


# ---------------------------------------------------------------------------
# Scenario 7: Stop Ripping → running CD job cancelled
# ---------------------------------------------------------------------------

def test_cd_stop_mid_rip_cancelled(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping)
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    cancel_all_running_jobs(session, cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert job_after.status == JobStatus.cancelled
    assert job_after.outcome == "cancelled"
    assert disc_after.status == DiscStatus.cancelled


# ---------------------------------------------------------------------------
# Scenario 8: ripping_draining=true → queued CD job is NOT started
# ---------------------------------------------------------------------------

def test_cd_pause_drain_blocks_start(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id)
    job = make_cd_rip_job(session, disc.id, drive_id)
    set_setting(session, "ripping_enabled", "true")
    set_setting(session, "ripping_draining", "true")
    session.commit()

    start_eligible_rip_jobs(session, cfg, factory)

    session.expire_all()
    job_after = session.get(RipJob, job.id)
    assert job_after.status == JobStatus.queued, "drain mode must block CD job start"


# ---------------------------------------------------------------------------
# Scenario 9: unconfirmed CD disc → encode jobs not dispatched
# ---------------------------------------------------------------------------

def test_cd_encode_gate_blocks_unconfirmed(db, _cd_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        name_confirmed=False, temp_name="Test Album")
    for t in disc.tracks:
        session.add(EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                              track_id=t.id, status=JobStatus.queued))
    session.commit()

    results = get_next_encode_jobs(session, "cd", 10, [])
    disc_encode_ids = [j.id for j in results if j.disc_id == disc.id]
    assert len(disc_encode_ids) == 0, "unconfirmed CD must NOT appear in encode queue"


# ---------------------------------------------------------------------------
# Scenario 10: name confirmed → CD encodes available from queue
# ---------------------------------------------------------------------------

def test_cd_encode_name_lock_unblocks(db, _cd_profile_id):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        name_confirmed=True, temp_name="Test Album")
    for t in disc.tracks:
        session.add(EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                              track_id=t.id, status=JobStatus.queued))
    session.commit()

    results = get_next_encode_jobs(session, "cd", 10, [])
    disc_encode_ids = [j.id for j in results if j.disc_id == disc.id]
    assert len(disc_encode_ids) > 0, "confirmed CD must have encodes available from queue"


# ---------------------------------------------------------------------------
# Scenario 11: PATCH temp-name on locked CD → 409
# ---------------------------------------------------------------------------

def test_cd_name_lock_server_409(flask_client):
    client, session, factory, drive_id, cfg, root = flask_client
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        name_confirmed=True, temp_name="Locked Album")
    session.commit()

    r = client.patch(f"/api/discs/{disc.id}/temp-name", json={"temp_name": "New Title"})
    assert r.status_code == 409, f"expected 409 on locked CD name, got {r.status_code}"


# ---------------------------------------------------------------------------
# Scenario 12: keep-best-result — improved re-rip updates track quality
# ---------------------------------------------------------------------------

def test_cd_keep_best_improved_updates_quality(db):
    """imperfect track re-ripped successfully → quality becomes good."""
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty")
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[1].rip_quality = RipQuality.good
    session.commit()

    good_result = {"success": True, "log": "", "return_code": 0, "dirty": False}
    _record_track_result(disc.id, tracks[0].track_number, good_result, "Drive 1", factory)

    session.expire_all()
    track1_after = session.get(CDTrack, tracks[0].id)
    assert track1_after.rip_quality == RipQuality.good, "successful re-rip must upgrade imperfect→good"


# ---------------------------------------------------------------------------
# Scenario 13: disc outcome computed over all tracks (existing + re-ripped)
# ---------------------------------------------------------------------------

def test_cd_outcome_computed_over_all_tracks(db, _cd_profile_id):
    """Pre-existing good track + re-ripped track now good → disc becomes clean."""
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                        temp_name="Test Album", name_confirmed=True)
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    # Existing state after prior rip: track1 imperfect, track2 good
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[1].rip_quality = RipQuality.good
    # Simulate re-rip: track1 is now good too
    tracks[0].rip_quality = RipQuality.good
    disc.rip_quality = "dirty"   # stale — _finish_cd_job will recompute
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_cd_job(job.id, "Drive 1", disc.id, factory,
                   ripped_track_numbers=[tracks[0].track_number], cfg=cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.rip_quality == "clean", (
        "disc outcome must be computed over all tracks; all good → clean"
    )
    assert disc_after.needs_rerip is False


# ---------------------------------------------------------------------------
# Scenario 14: re-rip with selective ripped_track_numbers leaves good track's
#               WAV, FLAC and encode jobs completely untouched
# ---------------------------------------------------------------------------

def test_cd_rerip_good_track_encode_untouched(db, _cd_profile_id):
    """
    When a re-rip job completes with ripped_track_numbers=[track1_number only],
    the good track2's existing done encode must stay done and no new encode is
    created for it; only track1's encode is superseded and re-queued.
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                        temp_name="Test Album", name_confirmed=True)
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    # Prior state: track1=imperfect (needs re-rip), track2=good (skip)
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[1].rip_quality = RipQuality.good
    # Both have existing done encode jobs (from the first rip)
    enc1 = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                     track_id=tracks[0].id, status=JobStatus.done)
    enc2 = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                     track_id=tracks[1].id, status=JobStatus.done)
    session.add(enc1); session.add(enc2)
    # Simulate re-rip: track1 improved to good
    tracks[0].rip_quality = RipQuality.good
    rerip_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    disc.status = DiscStatus.ripping
    session.commit()

    # Only track1 was ripped in this run
    _finish_cd_job(rerip_job.id, "Drive 1", disc.id, factory,
                   ripped_track_numbers=[tracks[0].track_number], cfg=cfg)

    session.expire_all()
    enc1_after = session.get(EncodeJob, enc1.id)
    enc2_after = session.get(EncodeJob, enc2.id)
    disc_after = session.get(Disc, disc.id)

    # track2 (good, not re-ripped): encode untouched
    assert enc2_after.status == JobStatus.done, "good track's encode must stay done after selective re-rip"
    # track1 (re-ripped): old encode superseded, new one queued
    assert enc1_after.status == JobStatus.superseded, "re-ripped track's old encode must be superseded"
    new_enc1 = session.scalar(
        select(EncodeJob)
        .where(EncodeJob.disc_id == disc.id, EncodeJob.track_id == tracks[0].id,
               EncodeJob.status == JobStatus.queued)
    )
    assert new_enc1 is not None, "re-ripped track must have a fresh queued encode job"
    assert disc_after.rip_quality == "clean", "disc should be clean after all tracks reach good"


# ---------------------------------------------------------------------------
# Scenario 15: PATCH temp-name while disc is ripping → 200, name_confirmed=True
# ---------------------------------------------------------------------------

def test_cd_temp_name_confirm_while_ripping(flask_client):
    """
    The ♫ auto-save path in DriveStatus.jsx and DataEditing.jsx calls PATCH
    /temp-name at any time, including while the disc is still ripping.
    The endpoint must succeed and set name_confirmed=True immediately.
    """
    client, session, factory, drive_id, cfg, root = flask_client
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping,
                        name_confirmed=False, temp_name=None)
    session.commit()

    r = client.patch(f"/api/discs/{disc.id}/temp-name", json={"temp_name": "My Album"})
    assert r.status_code == 200, f"PATCH temp-name while ripping must succeed, got {r.status_code}"

    data = r.get_json()
    assert data.get("name_confirmed") is True, "name_confirmed must be True after auto-save"
    assert data.get("temp_name") == "My Album"

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    assert disc_after.name_confirmed is True
    assert disc_after.status == DiscStatus.ripping, "status must remain ripping (not change to ripped)"


# ---------------------------------------------------------------------------
# Integration: re-rip invokes cdparanoia only for non-good tracks; good
# track's WAV is not rewritten
# ---------------------------------------------------------------------------

def test_cd_rerip_cdparanoia_skips_good_tracks(db, _cd_profile_id):
    """
    Run _run_cd_job_inner in fake_rip_mode for a disc where track1=imperfect
    and track2=good.  Only track1 must be ripped; track2's existing WAV must
    be byte-for-byte identical after the job.
    """
    import os as _os
    _os.environ["FAKE_CDPARANOIA_MAX_DURATION_SECONDS"] = "0.1"
    try:
        session, factory, drive_id, cfg, root = db
        disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping,
                            temp_name="Test Album", name_confirmed=True)
        tracks = sorted(disc.tracks, key=lambda t: t.track_number)
        tracks[0].rip_quality = RipQuality.imperfect   # needs re-rip
        tracks[1].rip_quality = RipQuality.good         # skip

        # Place a sentinel WAV for track2 so we can confirm it isn't rewritten
        cd_dir = cd_raw_dir(disc.id, root)
        cd_dir.mkdir(parents=True, exist_ok=True)
        sentinel = b"GOOD_TRACK_SENTINEL" * 100
        track2_wav = cd_dir / f"track{tracks[1].track_number:02d}.wav"
        track2_wav.write_bytes(sentinel)
        tracks[1].wav_filename = track2_wav.name

        rerip_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
        session.commit()

        # Run synchronously in test thread; /dev/null → fingerprint=None → check passes
        _run_cd_job_inner(rerip_job.id, "/dev/null", True, "Drive 1", cfg, False, factory)

        session.expire_all()
        disc_after   = session.get(Disc, disc.id)
        track1_after = session.get(CDTrack, tracks[0].id)
        track2_after = session.get(CDTrack, tracks[1].id)

        # cdparanoia ran for track1: WAV should exist in cd_dir
        track1_wav = cd_dir / f"track{tracks[0].track_number:02d}.wav"
        assert track1_wav.exists(), "track1 WAV must be created by fake cdparanoia"

        # cdparanoia did NOT run for track2: sentinel bytes intact
        assert track2_wav.read_bytes() == sentinel, (
            "track2 WAV must be unchanged — cdparanoia must not run for good tracks"
        )

        assert track1_after.rip_quality == RipQuality.good, "re-ripped track must be good after clean fake rip"
        assert track2_after.rip_quality == RipQuality.good, "good track quality must be preserved"
        assert disc_after.rip_quality == "clean", "disc must be clean when all tracks are good"
    finally:
        _os.environ.pop("FAKE_CDPARANOIA_MAX_DURATION_SECONDS", None)


# ===========================================================================
# XFAIL TESTS (target spec not yet implemented — strict so accidental passes fail CI)
# ===========================================================================

# ---------------------------------------------------------------------------
# Scenario 16: dirty CD reinsertion → auto-queues new RipJob [Step B] ✓
# ---------------------------------------------------------------------------

def test_cd_dirty_reinsertion_auto_queues(db):
    session, factory, drive_id, cfg, root = db
    fp = "cd-fp-dirty-reins-14"
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                        fingerprint=fp, needs_rerip=True)
    session.commit()

    _active, completed = _find_existing_disc(session, fp)
    assert completed is not None
    assert completed.rip_quality == "dirty"

    _handle_cd_reinsertion(session, completed, drive_id)
    session.flush()

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    new_jobs = session.scalars(
        select(RipJob).where(RipJob.disc_id == disc.id, RipJob.status == JobStatus.queued)
    ).all()
    assert len(new_jobs) == 1, "dirty CD reinsertion must queue exactly one new RipJob"
    assert disc_after.status == DiscStatus.queued
    assert disc_after.rip_attempt_count == 2


# ---------------------------------------------------------------------------
# Scenario 17: error CD reinsertion → auto-queues new RipJob [Step B] ✓
# ---------------------------------------------------------------------------

def test_cd_error_reinsertion_auto_queues(db):
    session, factory, drive_id, cfg, root = db
    fp = "cd-fp-error-reins-15"
    disc = make_cd_disc(session, drive_id, status=DiscStatus.error, fingerprint=fp)
    session.commit()

    _active, completed = _find_existing_disc(session, fp)
    assert completed is not None
    assert completed.status == DiscStatus.error

    _handle_cd_reinsertion(session, completed, drive_id)
    session.flush()

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    new_jobs = session.scalars(
        select(RipJob).where(RipJob.disc_id == disc.id, RipJob.status == JobStatus.queued)
    ).all()
    assert len(new_jobs) == 1, "error CD reinsertion must queue exactly one new RipJob"
    assert disc_after.status == DiscStatus.queued


# ---------------------------------------------------------------------------
# Scenario 18: cancelled CD reinsertion → auto-queues new RipJob [Step B] ✓
# ---------------------------------------------------------------------------

def test_cd_cancelled_reinsertion_auto_queues(db):
    session, factory, drive_id, cfg, root = db
    fp = "cd-fp-cancelled-reins-16"
    disc = make_cd_disc(session, drive_id, status=DiscStatus.cancelled, fingerprint=fp)
    session.commit()

    _active, completed = _find_existing_disc(session, fp)
    assert completed is not None
    assert completed.status == DiscStatus.cancelled

    _handle_cd_reinsertion(session, completed, drive_id)
    session.flush()

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    new_jobs = session.scalars(
        select(RipJob).where(RipJob.disc_id == disc.id, RipJob.status == JobStatus.queued)
    ).all()
    assert len(new_jobs) == 1, "cancelled CD reinsertion must queue exactly one new RipJob"
    assert disc_after.status == DiscStatus.queued


# ---------------------------------------------------------------------------
# Scenario 19: all tracks failed → disc=error (not ripped/dirty) [Step C]
# ---------------------------------------------------------------------------

def test_cd_all_tracks_failed_disc_error(db):
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping, temp_name="Test Album")
    for t in disc.tracks:
        t.rip_quality = RipQuality.failed
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_cd_job(job.id, "Drive 1", disc.id, factory, cfg=cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    # Desired: status=error (Failed outcome — no usable audio)
    # Current: status=ripped, rip_quality=dirty (any_bad=True sets dirty)
    assert disc_after.status == DiscStatus.error, (
        "disc with all-failed tracks must be error/Failed, not ripped/dirty"
    )


# ---------------------------------------------------------------------------
# Scenario 20: track hard-fail must not abort the whole disc [Step C]
# ---------------------------------------------------------------------------

def test_cd_track_hard_fail_no_abort(db):
    """
    Current code: _run_cd_job_inner calls _fail_cd_job on return_code=None → disc=error.
    Desired:  mark track failed, continue remaining tracks; _fail_cd_job only if ALL tracks fail.
    Test: simulates current behavior and asserts desired outcome (disc must NOT be error).
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping, temp_name="Test Album")
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    # Pre-record: track 1 hard-failed, track 2 is good
    tracks[0].rip_quality = RipQuality.failed
    tracks[1].rip_quality = RipQuality.good
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    # Simulate what _run_cd_job_inner currently does on hard-fail:
    # calls _fail_cd_job → disc=error (the wrong behavior Step C will fix).
    hard_fail = {"success": False, "log": "Timeout: process killed", "return_code": None}
    _fail_cd_job(job.id, "Drive 1", disc.id, hard_fail, factory)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    # Desired: disc should NOT be error when other tracks were/are good.
    # (Step C removes the early _fail_cd_job call; _finish_cd_job is reached instead.)
    assert disc_after.status != DiscStatus.error, (
        "hard track failure must not abort the disc when other tracks have good audio"
    )


# ---------------------------------------------------------------------------
# Scenario 21: `identifying` must never be set for CDs [Step E]
# ---------------------------------------------------------------------------

def test_cd_identifying_not_set(db):
    session, factory, drive_id, cfg, root = db
    # disc has no temp_name — currently causes _finish_cd_job to set identifying
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping, temp_name=None)
    for t in disc.tracks:
        t.rip_quality = RipQuality.good
    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _finish_cd_job(job.id, "Drive 1", disc.id, factory, cfg=cfg)

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    # Desired: ripped (Identification queue handles unnamed discs via album_title/name_confirmed)
    # Current: identifying (when disc.temp_name is None)
    assert disc_after.status == DiscStatus.ripped, (
        "CDs must never be set to 'identifying'; always use 'ripped' and let the queue filter"
    )
    assert disc_after.status != DiscStatus.identifying


# ---------------------------------------------------------------------------
# Scenario 22: keep-best — not-improved re-rip keeps original quality [Step D]
# ---------------------------------------------------------------------------

def test_cd_keep_best_no_improvement(db):
    """
    Re-ripping an imperfect track that now fails must keep the imperfect result
    (the existing WAV/FLAC are better than nothing).
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty")
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    # Prior state: track 1 is imperfect, has an existing WAV
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[0].wav_filename = "track01.wav"
    tracks[1].rip_quality = RipQuality.good
    session.commit()

    # Re-rip track 1 fails (rc=1 — worse than imperfect)
    fail_result = {"success": False, "log": "read error on sector 100", "return_code": 1}
    _record_track_result(disc.id, tracks[0].track_number, fail_result, "Drive 1", factory)

    session.expire_all()
    track1_after = session.get(CDTrack, tracks[0].id)
    # Desired: quality stays imperfect (not downgraded to failed)
    # Current: quality = failed (overwritten unconditionally)
    assert track1_after.rip_quality == RipQuality.imperfect, (
        "failed re-rip must not downgrade an imperfect track; keep the better result"
    )


# ---------------------------------------------------------------------------
# Scenario 23: only quality-improved tracks get superseded+fresh encodes [Step D]
# ---------------------------------------------------------------------------

def test_cd_rerip_only_improved_tracks_superseded(db, _cd_profile_id):
    """
    Track1 was not ripped this run (not improved — stays imperfect); its encode
    must NOT be superseded. Track2 improves to good and IS in ripped_track_numbers;
    its encode MUST be superseded.

    _run_cd_job_inner only adds tracks to ripped_in_this_run when improved=True,
    so tracks not in ripped_track_numbers never got a WAV replacement this run.
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                        temp_name="Test Album", name_confirmed=True)
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    # Prior state: both tracks imperfect
    tracks[0].rip_quality = RipQuality.imperfect
    tracks[1].rip_quality = RipQuality.imperfect
    enc1 = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                     track_id=tracks[0].id, status=JobStatus.done)
    enc2 = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                     track_id=tracks[1].id, status=JobStatus.done)
    session.add(enc1); session.add(enc2)
    # Re-rip: only track2 was ripped and improved to good; track1 not ripped this run
    tracks[1].rip_quality = RipQuality.good
    rerip_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    disc.status = DiscStatus.ripping
    session.commit()

    # Only track2 improved and is in ripped_track_numbers
    _finish_cd_job(rerip_job.id, "Drive 1", disc.id, factory,
                   ripped_track_numbers=[tracks[1].track_number],
                   cfg=cfg)

    session.expire_all()
    enc1_after = session.get(EncodeJob, enc1.id)
    enc2_after = session.get(EncodeJob, enc2.id)

    # track1 not in ripped_track_numbers → its encode untouched
    assert enc1_after.status == JobStatus.done, (
        "encode for track not in ripped_track_numbers must stay done"
    )
    # track2 improved → its encode is superseded
    assert enc2_after.status == JobStatus.superseded, (
        "encode for improved re-ripped track must be superseded"
    )


# ---------------------------------------------------------------------------
# Scenario 24: per-track WAV deleted once that track's FLAC is done [Step G]
# ---------------------------------------------------------------------------

def test_cd_per_track_wav_deleted_after_flac(db, _cd_profile_id):
    """
    After track 1's FLAC encode completes, track 1's WAV must be deleted.
    Track 2's WAV must be kept (its FLAC is not yet done).
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        temp_name="Test Album", name_confirmed=True)
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)
    for t in tracks:
        t.rip_quality = RipQuality.good

    # Create WAV files on disk
    raw = cd_raw_dir(disc.id, root)
    raw.mkdir(parents=True)
    wav1 = raw / f"track{tracks[0].track_number:02d}.wav"
    wav2 = raw / f"track{tracks[1].track_number:02d}.wav"
    wav1.write_bytes(b"\x00" * 1024)
    wav2.write_bytes(b"\x00" * 1024)
    tracks[0].wav_filename = wav1.name
    tracks[1].wav_filename = wav2.name
    disc.raw_path = str(raw.relative_to(root))
    session.commit()

    # Step G will add _cleanup_wav_for_track to cd_encoder.py.
    try:
        from encoder_service.cd_encoder import _cleanup_wav_for_track
    except ImportError:
        pytest.xfail("Step G: _cleanup_wav_for_track not yet in encoder_service/cd_encoder.py")

    # Only track 1's FLAC is done
    _cleanup_wav_for_track(disc.id, tracks[0].id, root, factory)

    # Desired: track 1's WAV gone, track 2's WAV still present
    assert not wav1.exists(), "WAV for FLAC-complete track must be deleted"
    assert wav2.exists(), "WAV for not-yet-encoded track must be kept"


# ---------------------------------------------------------------------------
# Scenario 25: failed→imperfect improvement triggers fresh encode jobs [Step D]
# ---------------------------------------------------------------------------

def test_cd_failed_to_imperfect_gets_fresh_encodes(db, _cd_profile_id):
    """
    A track that was previously failed and is re-ripped as imperfect gains
    usable audio for the first time. _finish_cd_job must supersede any stale
    encode jobs for that track (here: a done encode left over from a prior
    partial run) and queue a fresh one.
    """
    session, factory, drive_id, cfg, root = db
    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="dirty",
                        temp_name="Test Album", name_confirmed=True)
    tracks = sorted(disc.tracks, key=lambda t: t.track_number)

    # Prior state: track1=failed, track2=good with a done encode
    tracks[0].rip_quality = RipQuality.failed
    tracks[1].rip_quality = RipQuality.good
    stale_enc = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                          track_id=tracks[0].id, status=JobStatus.done)
    enc2 = EncodeJob(disc_id=disc.id, profile_id=_cd_profile_id,
                     track_id=tracks[1].id, status=JobStatus.done)
    session.add(stale_enc)
    session.add(enc2)

    # Re-rip: track1 improves from failed → imperfect; track2 untouched
    tracks[0].rip_quality = RipQuality.imperfect
    rerip_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    disc.status = DiscStatus.ripping
    session.commit()

    _finish_cd_job(rerip_job.id, "Drive 1", disc.id, factory,
                   ripped_track_numbers=[tracks[0].track_number],
                   cfg=cfg)

    session.expire_all()
    stale_after = session.get(EncodeJob, stale_enc.id)
    enc2_after  = session.get(EncodeJob, enc2.id)

    assert stale_after.status == JobStatus.superseded, (
        "failed→imperfect track gains usable audio; its stale encode must be superseded"
    )
    assert enc2_after.status == JobStatus.done, (
        "untouched track2 encode must remain done"
    )


# ---------------------------------------------------------------------------
# Scenario 26: failed CD re-queued by service restart; eject keeps error
# ---------------------------------------------------------------------------

def test_cd_eject_failed_disc_stays_error(db):
    """Failed CD: service restart re-queues it; user ejects before retry starts
    → disc must stay error, not become cancelled.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_cd_disc(session, drive_id, status=DiscStatus.error, quality=None,
                        fingerprint="fp-cd-eject-failed")
    track = CDTrack(disc_id=disc.id, track_number=1)
    session.add(track)

    failed_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.error)
    failed_job.outcome = "failed"
    session.flush()

    # Simulate service-restart re-detection
    disc.status = DiscStatus.queued
    retry_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.queued)
    session.flush()
    session.commit()

    disc.drive_id = None
    _cancel_queued_jobs_for_disc(session, disc)
    session.flush()

    disc_after = session.get(Disc, disc.id)
    retry_job_after = session.get(RipJob, retry_job.id)

    assert retry_job_after.status == JobStatus.cancelled, "retry job must be cancelled"
    assert disc_after.status == DiscStatus.error, (
        f"failed CD must stay error after eject, got {disc_after.status.value}"
    )


# ---------------------------------------------------------------------------
# Scenario 27: clean CD re-queued by service restart; eject keeps ripped/clean
# ---------------------------------------------------------------------------

def test_cd_eject_clean_disc_stays_ripped(db):
    """Clean CD that was re-queued by service restart; eject before retry
    → disc must stay ripped/clean, not become cancelled.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripped, quality="clean",
                        fingerprint="fp-cd-eject-clean")
    track = CDTrack(disc_id=disc.id, track_number=1)
    session.add(track)

    clean_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.done)
    clean_job.outcome = "clean"
    session.flush()

    # Simulate service-restart re-detection (rip_quality="dirty" triggers re-queue;
    # for the test purpose we just set up the state directly)
    disc.status = DiscStatus.queued
    retry_job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.queued)
    session.flush()
    session.commit()

    disc.drive_id = None
    _cancel_queued_jobs_for_disc(session, disc)
    session.flush()

    disc_after = session.get(Disc, disc.id)
    retry_job_after = session.get(RipJob, retry_job.id)

    assert retry_job_after.status == JobStatus.cancelled, "retry job must be cancelled"
    assert disc_after.status == DiscStatus.ripped, (
        f"clean CD must stay ripped after eject, got {disc_after.status.value}"
    )
    assert disc_after.rip_quality == "clean"


# ---------------------------------------------------------------------------
# Scenario 28: CD job aborts with some tracks already usable → disc stays ripped
# ---------------------------------------------------------------------------

def test_cd_rerip_fail_with_usable_tracks_stays_ripped(db):
    """CD job fails with a drive/device error (not a per-track failure).  Some
    tracks were already ripped good in a prior job.  _fail_cd_job must restore
    disc.status to ripped, not leave it at ripping or set it to error.
    """
    session, factory, drive_id, cfg, root = db

    disc = make_cd_disc(session, drive_id, status=DiscStatus.ripping, quality="dirty",
                        fingerprint="cd-fp-rerip-fail-28", tracks=3)
    tracks = session.scalars(
        select(CDTrack).where(CDTrack.disc_id == disc.id).order_by(CDTrack.track_number)
    ).all()
    # Tracks 1 and 2 ripped well in a prior job; track 3 is unripped
    tracks[0].rip_quality = RipQuality.good
    tracks[1].rip_quality = RipQuality.good
    session.flush()

    job = make_cd_rip_job(session, disc.id, drive_id, status=JobStatus.running)
    session.commit()

    _fail_cd_job(
        job.id, "Drive 1", disc.id,
        {"log": "cdparanoia: device vanished", "return_code": -1},
        factory,
    )

    session.expire_all()
    disc_after = session.get(Disc, disc.id)
    job_after = session.get(RipJob, job.id)

    assert disc_after.status == DiscStatus.ripped, (
        f"CD disc with usable tracks must be ripped after job abort, got {disc_after.status.value}"
    )
    assert job_after.status == JobStatus.error
    assert job_after.outcome == "failed"
