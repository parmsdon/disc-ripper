"""
SQLAlchemy models for Disc Ripper.

Schema covers:
- drives: physical optical drives and their environment/type assignment
- discs: a physical disc that has been (or is being) ripped
- catalog: synced from My Movies, represents known movies/series
- cd_tracks: per-track info for CDs
- lookup_candidates: CDDB/MusicBrainz candidate matches awaiting user selection
- encode_profiles: configurable encoding targets (mp3/flac/mp4/mkv etc.)
- rip_jobs: queue/status for ripping (DVD->ISO, CD->WAV)
- encode_jobs: queue/status for encoding (WAV->MP3/FLAC, ISO->MP4/MKV)
"""

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    Integer,
    String,
    Boolean,
    DateTime,
    ForeignKey,
    Text,
    Enum,
    Float,
    JSON,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


def naive_utcnow() -> datetime:
    """
    Current UTC time as a naive datetime, for use as a default/value for
    these models' DateTime columns (all "timestamp without time zone").

    Deliberately not datetime.now(timezone.utc) directly: psycopg2
    converts aware datetimes to the Postgres session's TimeZone setting
    before storing them in a tz-naive column, silently shifting the
    wall-clock value (e.g. +1h for Europe/London in BST). Stripping
    tzinfo here keeps the stored value as true UTC, matching what the
    deprecated datetime.utcnow() this replaces always stored.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class DiscType(str, enum.Enum):
    cd = "cd"
    dvd = "dvd"


class DiscStatus(str, enum.Enum):
    queued = "queued"
    ripping = "ripping"
    building = "building"
    identifying = "identifying"
    ripped = "ripped"
    encoding = "encoding"
    done = "done"
    error = "error"
    protected = "protected"
    cancelled = "cancelled"


class JobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    done = "done"
    error = "error"
    cancelled = "cancelled"
    superseded = "superseded"


class RipQuality(str, enum.Enum):
    good = "good"
    imperfect = "imperfect"
    failed = "failed"


class MediaType(str, enum.Enum):
    movie = "movie"
    series = "series"



# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class PhysicalDrive(Base):
    """
    Physical optical drive hardware, keyed by a stable identifier (e.g.
    udevadm ID_SERIAL) rather than device path, since device paths can
    shift between reboots or be reassigned between dev/prod.
    """
    __tablename__ = "physical_drives"

    id = Column(Integer, primary_key=True)
    hardware_id = Column(String, nullable=False, unique=True)
    # Space-separated region digits the drive is capable of playing, e.g.
    # "2" for a locked drive or "1 2 3 4 5 6 7 8" for a region-free drive.
    # Not a single integer - regionset can report multiple supported
    # regions. null = unknown.
    region = Column(String, nullable=True)
    region_known = Column(Boolean, nullable=False, default=False)
    last_seen_at = Column(DateTime, nullable=True)
    notes = Column(String, nullable=True)           # e.g. "Samsung SH-224 - replaced 2026-06"
    drive_model = Column(String, nullable=True)     # e.g. "ASUS DRW-24D5MT"

    drives = relationship("Drive", back_populates="physical_drive")


class Drive(Base):
    __tablename__ = "drives"

    id = Column(Integer, primary_key=True)
    device_path = Column(String, nullable=False)       # e.g. /dev/sr0
    env = Column(String, nullable=False)               # "dev" or "prod"
    drive_type = Column(Enum(DiscType), nullable=True)
    label = Column(String, nullable=True)
    active = Column(Boolean, default=True, nullable=False)
    physical_drive_id = Column(Integer, ForeignKey("physical_drives.id"), nullable=True)

    # Whether a disc is currently physically present, as last observed by
    # the ripper service's udev poll. Null = not yet observed (e.g. no
    # ripper service has polled this drive yet).
    media_present = Column(Boolean, nullable=True)

    # Whether the tray is physically open, as last observed by the ripper
    # service's CDROM_DRIVE_STATUS ioctl poll. Null = unknown/not yet checked.
    tray_open = Column(Boolean, nullable=True)

    # DB-based command queue: the API sets these, the ripper service picks
    # them up on its next poll and clears them once executed.
    pending_action = Column(String, nullable=True)     # "read_region" or "eject", null = none
    pending_action_requested_at = Column(DateTime, nullable=True)

    physical_drive = relationship("PhysicalDrive", back_populates="drives")
    rip_jobs = relationship("RipJob", back_populates="drive")
    discs = relationship("Disc", back_populates="drive", foreign_keys="Disc.drive_id")


class Catalog(Base):
    """Synced from My Movies (read-only source of truth)."""
    __tablename__ = "catalog"

    id = Column(Integer, primary_key=True)
    mymovies_id = Column(String, nullable=True, unique=True, index=True)
    title = Column(String, nullable=False)
    year = Column(Integer, nullable=True)
    media_type = Column(Enum(MediaType), default=MediaType.movie, nullable=False)
    # 100% populated in My Movies, but nullable here since catalog entries
    # may eventually come from other sources (e.g. manual entry) too.
    imdb_id = Column(String, nullable=True, index=True)
    upc = Column(String, nullable=True)
    raw_metadata = Column(JSON, nullable=True)
    synced_at = Column(DateTime, nullable=True)
    collection_number = Column(Integer, nullable=True)   # tblTitlePersonal.intCollectionNumber — shelf position
    edition           = Column(String,  nullable=True)   # tblTitles.nvcEdition; null = standard
    video_standard    = Column(String,  nullable=True)   # "PAL" / "NTSC"
    region_codes      = Column(String,  nullable=True)   # comma-separated region strings, e.g. "2" or "1,2"
    runtime_minutes   = Column(Integer, nullable=True)   # tblTitles.intRunningTime — film runtime in minutes

    # Unique per shelf number; partial (WHERE IS NOT NULL) so manually-created
    # entries without a shelf number don't conflict with each other.
    __table_args__ = (
        Index(
            "ix_catalog_collection_number_uniq",
            "collection_number",
            unique=True,
            postgresql_where=text("collection_number IS NOT NULL"),
        ),
    )

    discs = relationship("Disc", back_populates="catalog")


class Disc(Base):
    __tablename__ = "discs"

    id = Column(Integer, primary_key=True)
    type = Column(Enum(DiscType), nullable=False)
    status = Column(Enum(DiscStatus), default=DiscStatus.queued, nullable=False)

    drive_id = Column(Integer, ForeignKey("drives.id"), nullable=True)
    catalog_id = Column(Integer, ForeignKey("catalog.id"), nullable=True)

    created_at = Column(DateTime, default=naive_utcnow, nullable=False)
    ripped_at = Column(DateTime, nullable=True)

    raw_path = Column(String, nullable=True)           # path under datastore, e.g. dvd_store/raw/123
    error_message = Column(Text, nullable=True)

    # Disc identity key:
    #   CD  -> CDDB/MusicBrainz disc ID (computed from track lengths/offsets)
    #   DVD -> "ifo:<16-hex>" — content-based hash of VIDEO_TS IFO files
    disc_fingerprint = Column(String, nullable=True, index=True)
    # ISO 9660 / UDF volume label as reported by the disc or isoinfo.
    # Separate from disc_fingerprint so the content ID is never used as a
    # filename (colons are invalid on Windows/Samba). Set at insertion and
    # used for ISO file naming; backfilled from old plain disc_fingerprint
    # values for discs created before the content-based ID was introduced.
    volume_label = Column(String, nullable=True)

    # CD-specific album info (compilations use album_artist = "Various")
    album_title = Column(String, nullable=True)
    album_artist = Column(String, nullable=True)

    # Set true if any track came back imperfect/failed during ripping,
    # so a re-rip can be triggered next time the disc is inserted.
    needs_rerip = Column(Boolean, default=False, nullable=False)
    temp_name = Column(String, nullable=True)
    name_confirmed = Column(Boolean, default=False, nullable=False)

    # "clean" or "dirty" (recoverable dvdbackup read errors padded over -
    # see ripper_service.rip_worker.detect_dirty_rip), set once a DVD rip
    # completes successfully. Null until first successful completion. A
    # plain string, not the CDTrack.rip_quality enum above - distinct
    # concept, distinct value set.
    rip_quality = Column(String, nullable=True)
    rip_attempt_count = Column(Integer, nullable=False, default=1, server_default="1")
    rip_method = Column(String, nullable=True)   # "dvdbackup" or "makemkv"; None for legacy
    rip_reason = Column(String, nullable=True)   # why MakeMKV was triggered; kept after success

    # MusicBrainz fields (CD only). mb_disc_id is a SHA-1-based ID computed
    # from the TOC by libdiscid (distinct from disc_fingerprint, which is the
    # CDDB-style ID computed by cd-discid). mb_toc is the TOC string passed
    # to MB for fuzzy fallback when the exact disc ID has no releases.
    # mb_lookup_status: "pending" while the background thread is running,
    # "found"/"not_found"/"error" once it completes.
    mb_disc_id = Column(String, nullable=True)
    mb_toc = Column(String, nullable=True)
    mb_lookup_status = Column(String, nullable=True)
    # Which physical disc in the set this CD is (e.g. 1 of 2 for a 2-CD set).
    # Set from the first MusicBrainz candidate that matches our disc ID.
    mb_medium_position = Column(Integer, nullable=True)
    mb_medium_count = Column(Integer, nullable=True)
    mb_medium_title = Column(String, nullable=True)
    # MusicBrainz release UUID, set when the user confirms a candidate.
    # Same value across all physical discs from the same MB release,
    # enabling grouping of multi-disc sets.
    mb_release_id = Column(String, nullable=True, index=True)

    # Region(s) the drive supported at the time this disc was ripped, as a
    # space-separated digit string (same format as PhysicalDrive.region).
    # Captured as a snapshot for historical record even though the drive's
    # region could theoretically change later (discouraged, but possible).
    ripped_in_region = Column(String, nullable=True)
    imported = Column(Boolean, nullable=False, default=False, server_default="false")
    imported_filename = Column(String, nullable=True)
    # "auto" = matched during bulk import; "manual" = set by user via Identification tab.
    catalog_match_source = Column(String, nullable=True)

    # Set whenever the ripper detects this disc in a drive (insertion, reconciliation,
    # tray close).  Never cleared on removal so the audit tab can show "last seen in
    # Drive N at <time>" even after the disc has been removed.
    last_seen_drive_id = Column(Integer, ForeignKey("drives.id"), nullable=True)
    last_seen_at = Column(DateTime, nullable=True)

    # Set when this disc might be a duplicate of another (same fingerprint but
    # created as a separate disc because the ID couldn't be read at insertion).
    # FK uses SET NULL so deleting the referenced disc clears the pointer.
    possible_duplicate_of_id = Column(Integer, ForeignKey("discs.id", ondelete="SET NULL"), nullable=True)

    # FK to the RipJob that produced the currently-installed ISO.  Set whenever
    # a rip is installed or kept as keep-best winner; cleared to NULL when a
    # rescue ISO replaces a pipeline rip.  Used by the catalogue and rescue tab
    # to show figures from the right job, not the most-recent job.
    installed_rip_job_id = Column(Integer, ForeignKey("rip_jobs.id", ondelete="SET NULL"), nullable=True)

    drive = relationship("Drive", back_populates="discs", foreign_keys=[drive_id])
    last_seen_drive = relationship("Drive", foreign_keys=[last_seen_drive_id])
    catalog = relationship("Catalog", back_populates="discs")
    tracks = relationship("CDTrack", back_populates="disc", cascade="all, delete-orphan")
    lookup_candidates = relationship("LookupCandidate", back_populates="disc", cascade="all, delete-orphan")
    rip_jobs = relationship(
        "RipJob",
        back_populates="disc",
        passive_deletes=True,
        foreign_keys="RipJob.disc_id",
    )
    encode_jobs = relationship("EncodeJob", back_populates="disc", cascade="all, delete-orphan")
    rescue_file = relationship("RescueFile", back_populates="disc", uselist=False, cascade="all, delete-orphan")


class CDTrack(Base):
    __tablename__ = "cd_tracks"

    id = Column(Integer, primary_key=True)
    disc_id = Column(Integer, ForeignKey("discs.id"), nullable=False)

    track_number = Column(Integer, nullable=False)
    title = Column(String, nullable=True)
    artist = Column(String, nullable=True)      # per-track artist, for compilations
    duration_seconds = Column(Float, nullable=True)
    wav_filename = Column(String, nullable=True)

    rip_quality = Column(Enum(RipQuality), nullable=True)
    rip_log = Column(Text, nullable=True)

    disc = relationship("Disc", back_populates="tracks")
    encode_jobs = relationship("EncodeJob", back_populates="track")


class LookupCandidate(Base):
    """CDDB/MusicBrainz candidate match for a disc, awaiting user selection."""
    __tablename__ = "lookup_candidates"

    id = Column(Integer, primary_key=True)
    disc_id = Column(Integer, ForeignKey("discs.id"), nullable=False)

    source = Column(String, nullable=False)     # "musicbrainz" or "cddb"
    candidate_data = Column(JSON, nullable=False)
    selected = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=naive_utcnow, nullable=False)

    disc = relationship("Disc", back_populates="lookup_candidates")


class EncodeProfile(Base):
    __tablename__ = "encode_profiles"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    media_type = Column(String, nullable=False)      # "dvd" or "cd"
    output_folder = Column(String, nullable=False)   # relative path under datastore_root, e.g. "dvd_store/extract"
    tool = Column(String, nullable=False)            # "handbrake", "ffmpeg", "flac"
    tool_params = Column(Text, nullable=True)        # JSON string of tool arguments/options
    depends_on_profile_id = Column(Integer, ForeignKey("encode_profiles.id"), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    display_order = Column(Integer, nullable=False, default=0)

    depends_on = relationship(
        "EncodeProfile",
        foreign_keys=[depends_on_profile_id],
        back_populates="dependents",
        remote_side=[id],
    )
    dependents = relationship(
        "EncodeProfile",
        foreign_keys=[depends_on_profile_id],
        back_populates="depends_on",
    )
    encode_jobs = relationship("EncodeJob", back_populates="profile")


class RipJob(Base):
    __tablename__ = "rip_jobs"

    id = Column(Integer, primary_key=True)
    disc_id = Column(Integer, ForeignKey("discs.id", ondelete="SET NULL"), nullable=True)
    drive_id = Column(Integer, ForeignKey("drives.id"), nullable=True)

    status = Column(Enum(JobStatus), default=JobStatus.queued, nullable=False)
    created_at = Column(DateTime, default=naive_utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    error_message = Column(Text, nullable=True)
    log = Column(Text, nullable=True)

    # When the countdown ends and ripping is allowed to begin. Recomputed
    # if the job is rolled back to queued (e.g. max_rippers decreased).
    scheduled_start = Column(DateTime, nullable=True)

    # Live progress, parsed from dvdbackup/mkisofs stdout while running.
    progress_percent = Column(Integer, nullable=True)
    progress_stage = Column(String, nullable=True)     # e.g. "Copying Title, part 1/4"
    progress_updated_at = Column(DateTime, nullable=True)  # last time progress was written

    # Per-job outcome fields — populated at job completion.
    # outcome: clean / dirty / failed / cancelled
    # dvdbackup_outcome: clean / dirty / timed_out / failed / not_run / unknown
    # makemkv_outcome: clean / failed / not_run / unknown
    outcome           = Column(String, nullable=True)
    dvdbackup_outcome = Column(String, nullable=True)
    makemkv_outcome   = Column(String, nullable=True)
    dvdbackup_seconds = Column(Float,  nullable=True)
    makemkv_seconds   = Column(Float,  nullable=True)
    iso_size_bytes    = Column(BigInteger, nullable=True)
    # Sum of zero-filled bytes in the ISO (dvdbackup: padding N blocks × 2048;
    # MakeMKV: from failed-read log lines where measurable; NULL = unknown).
    unreadable_bytes  = Column(BigInteger, nullable=True)
    # Subset of unreadable_bytes that fall inside the main-feature title set
    # (largest total VOB size). NULL = analysis not done or failed; 0 = intact.
    main_title_unreadable_bytes = Column(BigInteger, nullable=True)

    disc = relationship("Disc", back_populates="rip_jobs", foreign_keys=[disc_id])
    drive = relationship("Drive", back_populates="rip_jobs")


class EncodeJob(Base):
    __tablename__ = "encode_jobs"

    id = Column(Integer, primary_key=True)
    disc_id = Column(Integer, ForeignKey("discs.id"), nullable=False)
    profile_id = Column(Integer, ForeignKey("encode_profiles.id"), nullable=False)
    track_id = Column(Integer, ForeignKey("cd_tracks.id"), nullable=True)

    status = Column(Enum(JobStatus), default=JobStatus.queued, nullable=False)
    source_file = Column(String, nullable=True)
    output_path = Column(String, nullable=True)
    created_at = Column(DateTime, default=naive_utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    error_message = Column(Text, nullable=True)
    progress_percent = Column(Integer, nullable=True)
    progress_stage = Column(String, nullable=True)
    eta_seconds = Column(Integer, nullable=True)
    log = Column(Text, nullable=True)

    disc = relationship("Disc", back_populates="encode_jobs")
    profile = relationship("EncodeProfile", back_populates="encode_jobs")
    track = relationship("CDTrack", back_populates="encode_jobs")


class RipLogEvent(Base):
    """Activity log: one row per notable disc/track ripping event."""
    __tablename__ = "rip_log_events"

    id = Column(Integer, primary_key=True)
    occurred_at = Column(DateTime, nullable=False)
    drive_label = Column(String, nullable=True)
    # Nullable FK with ON DELETE SET NULL so log entries survive disc row deletion.
    disc_id = Column(Integer, ForeignKey("discs.id", ondelete="SET NULL"), nullable=True)
    working_title = Column(String, nullable=True)
    track_number = Column(Integer, nullable=True)
    # "disc_inserted", "rip_started", "rip_completed", "rip_failed",
    # "dvdbackup_dirty", "dvdbackup_protected", "dvdbackup_failed",
    # "makemkv_fallback", "makemkv_completed", "makemkv_failed",
    # "track_started", "track_completed", "disc_ejected"
    event_type = Column(String, nullable=False)
    # "clean", "dirty", "error", "protected", "good", "imperfect", "failed"
    outcome = Column(String, nullable=True)
    elapsed_seconds = Column(Float, nullable=True)
    # Short human-readable detail: error snippet, reason, dirty line, etc.
    detail = Column(String, nullable=True)


class RescueRun(Base):
    """A single rescue action on the rescue drive (available in both envs)."""
    __tablename__ = "rescue_runs"

    id = Column(Integer, primary_key=True)
    disc_id = Column(Integer, ForeignKey("discs.id", ondelete="SET NULL"), nullable=True)
    drive_label = Column(String, nullable=True)
    # "ddrescue" | "make_iso_and_replace" | "clear_files"
    action = Column(String, nullable=False)
    # "pending" | "running" | "done" | "failed" | "cancelled" | "interrupted"
    status = Column(String, nullable=False, default="pending")
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    # Last LOG_TAIL_BYTES of CR/ANSI-processed output. Full raw log is on disk.
    log = Column(Text, default="", nullable=True)
    cancel_requested = Column(Boolean, default=False, nullable=False)
    # Stored relative to rescue_dir so storage can be moved without DB changes.
    iso_path = Column(String, nullable=True)
    fingerprint_mismatch = Column(Boolean, default=False, nullable=False)
    # Current size of the primary output file (ddrescue: .img; make_iso: .iso).
    output_bytes = Column(BigInteger, nullable=True)
    env = Column(String, nullable=False, default="dev")
    created_at = Column(DateTime, default=naive_utcnow, nullable=False)

    # Bytes in unreadable sectors after ddrescue completes (NULL until then).
    ddrescue_unreadable_bytes = Column(BigInteger, nullable=True)

    # Total processed chars written to the log file (monotonically increasing).
    # Enables the API to detect when the sliding log window has scrolled past
    # a client's stored offset and return a reset flag.
    log_total_bytes = Column(BigInteger, nullable=True)

    # Live mapfile progress (written by the worker every ~10 s while ddrescue runs).
    mapfile_total_bytes    = Column(BigInteger, nullable=True)
    mapfile_rescued_bytes  = Column(BigInteger, nullable=True)
    mapfile_bad_bytes      = Column(BigInteger, nullable=True)
    mapfile_untried_bytes  = Column(BigInteger, nullable=True)
    # pass number as string ("1", "2", …)
    mapfile_phase          = Column(String(20), nullable=True)
    # current status character from mapfile status line (?, *, /, -, +)
    mapfile_status_char    = Column(String(2), nullable=True)
    mapfile_updated_at     = Column(DateTime, nullable=True)
    # Last time rescued_bytes increased — used for stall detection.
    mapfile_rescued_at     = Column(DateTime, nullable=True)

    # Rescued bytes from the mapfile at the START of this run (before pass 1).
    # Computed delta = mapfile_rescued_bytes - rescued_bytes_start = "this run's gain".
    rescued_bytes_start = Column(BigInteger, nullable=True)

    # Bytes of unread sectors that fall inside the main-feature title set.
    # Determined after each ddrescue pass and each make_iso_and_replace by
    # intersecting the ddrescue mapfile unread extents with VOB extents from isoinfo.
    # NULL = not yet analyzed or analysis failed; 0 = main title intact.
    # During a live ddrescue run this is updated on each mapfile poll (live estimate)
    # and then overwritten with the final value at run end.
    main_title_unreadable_bytes = Column(BigInteger, nullable=True)

    # Cached main-title VOB extents from isoinfo, as JSON [[start, end], ...].
    # Written once when isoinfo first succeeds; reused for every live-update
    # intersection until the run ends.  NULL = not yet available.
    vts_extents_json = Column(Text, nullable=True)

    # For delete-disc clear_files: folder path relative to rescue_dir when the
    # disc row is deleted before the worker executes the run.
    target_folder = Column(String, nullable=True)

    # Set when rescue files are cleared (clear_files action or automatic cleanup
    # after a clean Make ISO & Replace).  NULL = active run; non-NULL = cleared.
    # Drive pills and comparison queries filter cleared_at IS NULL; keep-best
    # intentionally reads all runs including cleared ones.
    cleared_at = Column(DateTime, nullable=True)

    disc = relationship("Disc", foreign_keys=[disc_id])


class RescueFile(Base):
    """Tracks per-disc rescue folder state for the DVD Catalogue.

    One row per disc with rescue files on disk (disc_id NOT NULL).
    Orphan rows (disc_id NULL) represent folders with no matching disc.
    """
    __tablename__ = "rescue_files"

    id = Column(Integer, primary_key=True)
    # NULL for orphan folders; CASCADE so the row is removed with the disc.
    disc_id = Column(Integer, ForeignKey("discs.id", ondelete="CASCADE"), nullable=True, unique=True)
    env = Column(String, nullable=False)
    # Folder name relative to rescue_dir, e.g. "507-ABCD1234".
    folder = Column(String, nullable=False)
    image_bytes = Column(BigInteger, nullable=True)
    total_bytes = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False)

    disc = relationship("Disc", back_populates="rescue_file")

    __table_args__ = (
        UniqueConstraint("env", "folder", name="uq_rescue_files_env_folder"),
    )


class Setting(Base):
    """Generic key/value app settings (e.g. max_rippers)."""
    __tablename__ = "settings"

    key = Column(String, primary_key=True)
    value = Column(String, nullable=False)


class SyncState(Base):
    """Singleton row (id=1) tracking My Movies sync progress and last result.

    Stored in the DB so all gunicorn workers share the same state and it
    survives restarts.  The running/started_at pair acts as a cross-process
    mutex: trigger_sync() atomically flips running=TRUE only when it is FALSE
    (or the timestamp is stale), preventing concurrent syncs.
    """
    __tablename__ = "sync_state"

    id = Column(Integer, primary_key=True)          # always 1
    running = Column(Boolean, nullable=False, default=False)
    started_at = Column(DateTime, nullable=True)
    progress_current = Column(Integer, nullable=True)
    progress_total = Column(Integer, nullable=True)
    progress_updated_at = Column(DateTime, nullable=True)  # last time progress was written to DB
    finished_at = Column(DateTime, nullable=True)
    last_synced = Column(Integer, nullable=True)
    last_inserted = Column(Integer, nullable=True)
    last_updated = Column(Integer, nullable=True)
    last_errors = Column(Integer, nullable=True)
    last_duration_seconds = Column(Float, nullable=True)
    last_error_message = Column(Text, nullable=True)
