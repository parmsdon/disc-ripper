# CD Pipeline — As-Is Documentation

Generated from code review, December 2026. This documents the **current** implemented
behaviour, not the intended spec. See §8 for discrepancies vs `RIP_WORKFLOW_SPEC.md`.

---

## 1. Insertion and detection

The ripper service polls every 3 seconds (ripper machine only; app/DB machine has
`drives: []`).

**Media detection** (`ripper_service/main.py` poll loop):

1. For each configured drive, `udevadm info --query=all --name=/dev/srX` is inspected.
   A CD is confirmed by `ID_CDROM_CD=1` in the output.

2. TOC is read via `cd-discid <device>` → CDDB-style fingerprint stored as
   `disc.disc_fingerprint`. Format: `<tracks> <offsets…> <total_seconds>`.

3. The MB disc ID is computed via `discid.read(device_path)` (Python `discid` library,
   wrapping libdiscid). Result stored as `disc.mb_disc_id` and `disc.mb_toc`.
   These are distinct from the CDDB fingerprint; the CDDB ID is the dedup key.

4. `_find_existing_disc(session, disc_fingerprint)` checks for prior `Disc` rows with
   the same fingerprint, returning `(active_disc, completed_disc)`.

**Reinsertion handling by prior state:**

| Prior state | Action |
|---|---|
| **Active** (`queued/ripping/building`) | Update `disc.drive_id` to current drive. If `mb_lookup_status in (None, "error")` and `mb_disc_id` is set, re-trigger MB lookup. No new job created. |
| **Completed**, `status = error` or `status = cancelled` or `rip_quality = "dirty"` | Update `disc.drive_id`. Log "awaiting user action". If MB lookup status is None/error and mb_disc_id is set, re-trigger MB lookup. **Does NOT create a new RipJob — no auto re-rip.** |
| **Completed**, clean or any other terminal state | Update `disc.drive_id`. Log "ignoring reinsertion". Re-trigger MB if needed. No action. |
| **New disc** | Create `Disc` (type=cd, status=queued), `CDTrack` rows from TOC (one per track, with `duration_seconds`), `RipJob` (status=queued). Compute and store `mb_disc_id`/`mb_toc`. Trigger MB background lookup. |

**User action required for error/dirty/cancelled CDs**: the UI offers no re-rip button.
The user must delete the disc record in CD Catalogue and re-insert the disc to start
a fresh rip. See §8, inconsistency #1.

---

## 2. MusicBrainz/Discogs lookup

**Trigger points:**
- New disc detected.
- Active disc reinserted with `mb_lookup_status in (None, "error")`.
- Error/dirty/cancelled disc reinserted (same condition).

**MusicBrainz lookup** (`ripper_service/mb_lookup.py`):

Runs in a background thread via `lookup_queue.submit_lookup()`. Never blocks the poll
loop.

1. `musicbrainzngs.get_releases_by_discid(disc_id, toc=toc, includes=["recordings",
   "artist-credits"], cdstubs=False)`.

2. HTTP backoff: delay sequence `[0, 5, 15, 60]` seconds on 503 or network errors;
   returns `None` (error) on exhaustion.

3. Each release is normalised by `_normalize_release(release, mb_disc_id)`:
   - Finds the medium inside the release whose disc IDs include `mb_disc_id`.
   - If found: sets `medium_position`, `medium_count`, `medium_title`, track list.
   - If not found (fuzzy TOC match): `medium_position` left as `None`.

4. Each normalised release is stored as a `LookupCandidate` row (source="musicbrainz",
   selected=False, candidate_data=JSON).

5. `disc.mb_lookup_status` → "found" / "not_found" / "error".

6. `disc.mb_medium_position` / `mb_medium_count` / `mb_medium_title` are populated
   from the first candidate that has a confirmed disc-ID match.

**Discogs fallback** (`ripper_service/discogs_lookup.py`):

Triggered automatically when MB returns results but `mb_medium_position is None AND
mb_medium_count > 1` (fuzzy multi-disc match — MB found the album but couldn't
confirm which disc in the set this physical disc is).

1. `search_discogs(title, token)` — searches for the MB title.
2. For each result: `get_release(release_id, token)` → `normalize_discogs_release()`.
3. Only multi-disc releases (tracklist positions in "N-T" format) are kept.
4. Each disc in the set is stored as a separate `LookupCandidate` (source="discogs").
5. HTTP backoff: `[0, 5, 15, 60]` on 429/503.

**After lookup, the user picks a candidate via ♫:**
- Drive card: ♫ button opens `MbPopover` while disc is still inserted.
  Picking a candidate auto-saves `temp_name` and sets `name_confirmed = true` immediately
  (no Save click required) — but only if the rip is complete (`isCompleted`).
  While ripping, ♫ fills `temp_name` only; Save button becomes active but is not auto-triggered.
- Identification tab (DataEditing): CdIdentifyPanel, opened for ejected discs pending
  identification.
- CD Catalogue: "Re-identify" button reopens CdIdentifyPanel for identified discs.

**`disc.mb_release_id`** is set by `identify_cd` (PATCH `/<id>/identify-cd`) from
the selected candidate's `mb_release_id` field, used for cover art download.

---

## 3. Rip: cdparanoia per track

**Entry point**: `ripper_service/job_starter.py`, `_run_cd_job_inner()`.

**Rule 4 fingerprint check**: before any filesystem I/O, re-reads the TOC from hardware
via `read_table_of_contents()` and compares to `disc.disc_fingerprint`. A definite
mismatch cancels the job and sets `disc.status = cancelled`.

**Per-track loop**:

For each CDTrack in ascending track order:

1. Launch cdparanoia:
   - Real hardware: `cdparanoia -d <device> -w <track_number> <scratch_wav_path>`
   - Fake mode: `python3 -m ripper_service.fake_tools.fake_cdparanoia …`
   - Output WAV: `{scratch_dir}/{disc_id}/track{NN:02d}.cdda.wav`

2. Progress: parsed from cdparanoia stderr header lines
   (`Ripping from sector X … to sector Y`) and progress lines
   (`== PROGRESS == … | <current_sector> …`).
   Progress `= (current - start) / (end - start) * 100`, written to `rip_job.progress_percent`.

3. Track timeout: `track_timeout_seconds` (default 600 s). A `threading.Timer` fires
   SIGTERM then SIGKILL on the subprocess. The timeout is logged as a cdparanoia error
   line and sets `return_code = None`.

4. Dirty detection: scan cdparanoia stderr with
   `r'(read error|jitter|skip|can.t read|uncorrectable)'` (case-insensitive, best-effort).
   Comment in code: "Patterns may need refinement against real scratched-disc output."

5. `_record_track_result()` determines per-track quality:
   - `return_code = 0` and dirty flag absent → `rip_quality = good`
   - `return_code = 0` but dirty detected → `rip_quality = imperfect`; `disc.rip_quality = "dirty"` immediately; `disc.needs_rerip = True`
   - `return_code != 0` (non-None) → `rip_quality = failed`; same disc-level effects as imperfect
   - `return_code = None` (hard failure / timeout) → abort entire disc, call `_fail_cd_job()`

6. After each track, WAV is moved from scratch to NFS:
   `cd_store/raw/{disc_id}/track{NN:02d}.wav`. `track.wav_filename` is set to this filename.

**No per-track retries**. cdparanoia runs once per track.

**After all tracks complete** (`_finish_cd_job()`):

1. `_mark_cd_building(rip_job_id, label)` — logs only; no disc status change.
   CDs remain in `status = ripping` through the WAV-move phase.

2. `disc.rip_quality = "clean"` if all tracks good; `"dirty"` if any imperfect/failed.

3. `disc.status = ripped` if `disc.temp_name` is set; else `identifying`.

4. `rip_job.status = done`.

5. `create_encode_jobs(session, disc_id, "cd")` — queues encode jobs (gated on
   `name_confirmed`; jobs are created but won't start until lock).

**Hard failure** (`_fail_cd_job()`):

- `rip_job.status = error`
- `disc.status = error`
- Scratch files cleaned up.

**WAV files kept/deleted**:

- Raw WAVs at `cd_store/raw/{disc_id}/` are kept until `_cleanup_wavs_if_flac_complete()`
  runs after each FLAC encode job. That function checks whether every ripped CDTrack now
  has a done FLAC encode; if so, it deletes all WAVs for that disc.
- If any track has `rip_quality = failed`, WAVs are **not** deleted (to allow selective
  re-rip of surviving tracks on future disc insertion).

**Scratch vs raw folders**:

| Stage | Location | Path |
|---|---|---|
| During rip | Scratch (local to ripper) | `{scratch_dir}/{disc_id}/track{NN:02d}.cdda.wav` |
| After rip | NFS | `cd_store/raw/{disc_id}/track{NN:02d}.wav` |

---

## 4. Naming and identification

**Working title** (`disc.temp_name`):

- Pre-filled from disc detection if a matching completed disc already has one.
- Visible and editable on the drive card from `status = queued` onwards.
- Set by typing and clicking Save, or by picking a ♫ candidate.

**CD naming rules** (drive card):

- Empty or unchanged → Save button greyed.
- Text edited → Save button active. Editing also calls `PATCH /<id>/unconfirm` to
  set `name_confirmed = false`.
- Picking a ♫ candidate → auto-saves immediately, sets `name_confirmed = true` (if rip
  is complete).
- After Save or ♫ pick with rip complete → `name_confirmed = true`, Save greyed.

**Name lock** (`name_confirmed = true AND status ∈ {ripped, encoding, done}`):

- Drive card input becomes read-only.
- Save button disabled.
- ♫ button opens read-only (candidates visible, not selectable).
- For CDs there is no ISO rename; the lock simply unblocks the encoder.

**`status = identifying`**: set by `_finish_cd_job()` when `disc.temp_name` is `None`
at rip completion. The disc appears in the Identification queue (DataEditing tab) with a
"Name not confirmed" flag. Setting a name via `PATCH /<id>/temp-name` transitions
`status → ripped`.

**Identification queue membership** (`api/routes/discs.py`):

- `status NOT IN (queued, ripping, building, cancelled)`
- AND (`album_title IS NULL` for CDs OR `name_confirmed = false`)

**`PATCH /<id>/identify-cd`** (CdIdentifyPanel submit):

Sets `disc.album_title`, `disc.album_artist`, `disc.mb_release_id`, per-track `title`/`artist`,
marks `selected_candidate_id` on `lookup_candidates`. For Discogs candidates, also syncs
`mb_medium_position`/`mb_medium_count` onto the disc for multi-disc suffix logic.
Kicks off background cover download (force=True, so re-identification refreshes the cover).

**Cover art**:

Cached at `cd_store/covers/{disc_id}.jpg`. Downloaded from:
- MusicBrainz candidates: `https://coverartarchive.org/release/{mb_release_id}/front-500`
- Discogs candidates: `image_url` from the Discogs release

---

## 5. Encodes

**Encode job creation** (`common/encode_queue.py`, `create_encode_jobs()`):

Called at rip completion and after a re-rip. For CDs: one `EncodeJob` per enabled
`EncodeProfile` per `CDTrack`. Idempotent — skips combinations that already have a
non-error job.

**Current CD encode profiles** (seeded by `scripts/seed.py`):

| Name | Tool | Depends on |
|---|---|---|
| CD FLAC | `flac` | (none) |
| CD MP3 320 | `ffmpeg` (libmp3lame) | CD FLAC |

**`name_confirmed` gate**: the encoder service (`encoder_service/main.py`) checks
`disc.name_confirmed` before starting a job. Jobs are queued at rip completion but won't
start until the name is locked.

**FLAC encode** (`encoder_service/cd_encoder.py`, `encode_flac()`):

- Input: `cd_store/raw/{disc_id}/track{NN:02d}.wav`
- Output: `{output_folder}/{disc_id}/track{NN:02d}.flac`
- Tool: `flac --compression-level-{N}` (default level 8).
- Progress: parsed from `flac` stderr `"NN% complete"` lines.
- After success: `_cleanup_wavs_if_flac_complete()` — deletes WAVs if all tracks
  now have done FLAC jobs (and no track has `rip_quality = failed`).

**MP3 encode** (`encode_mp3()`):

- Input: FLAC output from the dependency job (`dep_job.output_path`).
- Output: `{output_folder}/{disc_id}/track{NN:02d}.mp3`
- Tool: `ffmpeg -codec:a libmp3lame -b:a {bitrate}` (default 320k).
- Progress: parsed from ffmpeg `time=HH:MM:SS` lines, using `track.duration_seconds`.

**Re-rip encode invalidation** (`common/encode_invalidation.py`):

When a CD re-rip completes, `invalidate_encode_jobs_for_rerip(session, disc_id,
datastore_root, track_ids=ripped_ids)` supersedes prior encode jobs for the re-ripped
tracks and queues fresh ones.

---

## 6. Library

**`common/library_gen.py`, `generate_library()`** — called from Flask API
(`api/routes/library.py`) or directly via `scripts/generate_library.py`.

**CD eligibility criteria:**

- `disc.type = cd`
- `disc.album_title IS NOT NULL`
- `disc.status IN (ripped, encoding, done)`
- At least one `CDTrack` with `wav_filename IS NOT NULL`
- All (track, profile_id) combinations for enabled CD profiles have `EncodeJob.status = done`

**Folder layout** (`library/`):

```
cd/
├── flac/
│   └── {Artist}/
│       └── {Album}/
│           ├── {NN} - {Title}.flac          # single-artist albums
│           ├── {NN} - {Title} [{Artist}].flac  # compilations
│           └── cover.jpg
└── mp3/
    └── {Artist}/
        └── {Album}/
            ├── {NN} - {Title}.mp3
            └── cover.jpg
```

- **Compilations**: detected when `disc.album_artist.lower()` contains "various".
  Artist folder becomes "Various"; track filenames include `[{TrackArtist}]`.
- **Sanitisation** (`_sanitize()`): `: ` → ` - `; `:` → `-`; then
  `[/\\|?*<>"]` → `_`.
- Files are **hard links** (not copies); `os.link()` is used throughout.
  Cross-device EXDEV errors are logged but do not abort the run.
- Library is wiped and rebuilt from scratch on each run; section folder inodes are
  preserved (see CLAUDE.md library folder rule).

**Tagging** (`common/cd_tagger.py`):

Tags are written **in-place** to the encode output files before hard-linking.
Only files whose tags differ from the desired values are modified.

| Tag | FLAC (VorbisComment) | MP3 (ID3v2.3) |
|---|---|---|
| Title | TITLE | TIT2 |
| Artist | ARTIST | TPE1 |
| Album | ALBUM | TALB |
| Album artist | ALBUMARTIST | TPE2 |
| Track number | TRACKNUMBER / TRACKTOTAL | TRCK (N/Total) |
| Disc number | DISCNUMBER / DISCTOTAL | TPOS |
| Year | DATE | TDRC |
| Cover art | Embedded FLAC Picture | APIC:cover |

- `discnumber` / `disctotal` come from `disc.mb_medium_position` /
  `disc.mb_medium_count` (set during MB lookup or Discogs identification).
- `year` comes from the selected `LookupCandidate.candidate_data["year"]`.
- Cover is embedded from the cached `cd_store/covers/{disc_id}.jpg`.

**Cover download** during library generation:

If `covers/{disc_id}.jpg` does not exist and `disc.mb_release_id` is set, the library
generator calls `fetch_cover()` to download it from CAA. The URL is:
`https://coverartarchive.org/release/{mb_release_id}/front-500`

---

## 7. Status inventory

### `disc.status` values used for CDs

| Status | When set | Drive card pill |
|---|---|---|
| `queued` | Disc inserted (new) | Reading (orange) |
| `ripping` | cdparanoia active (also during WAV-move phase) | Ripping (orange) |
| `building` | **Never reached by CDs** (removed by fix in commit 72a0bd2) | — |
| `identifying` | Rip complete, `disc.temp_name` is None | Clean or Dirty pill (no active job) |
| `ripped` | Rip complete, temp_name set, name not yet locked | Clean or Dirty |
| `encoding` | Not explicitly set during CD pipeline | Clean or Dirty |
| `done` | Not explicitly set after last encode | Clean or Dirty |
| `error` | Hard failure (timeout, return_code=None) | Failed (red) |
| `protected` | Not applicable to CDs | — |
| `cancelled` | Ejected / fingerprint mismatch / Stop Ripping | Not ripped (grey) |

### `rip_jobs.status` values for CDs

| Status | Meaning |
|---|---|
| `queued` | Waiting for `start_eligible_rip_jobs` |
| `running` | cdparanoia subprocess(es) active |
| `done` | All tracks ripped, WAVs moved |
| `error` | Hard failure |
| `cancelled` | Stopped/ejected/fingerprint mismatch |
| `superseded` | Replaced by a re-rip |

### `cd_tracks.rip_quality`

| Value | Meaning |
|---|---|
| `good` | cdparanoia exited 0, no dirty log lines |
| `imperfect` | cdparanoia exited 0, dirty lines detected in stderr |
| `failed` | cdparanoia exited with non-zero / non-None return code |

### `disc.rip_quality`

| Value | Meaning |
|---|---|
| `"clean"` | All tracks `good` |
| `"dirty"` | Any track `imperfect` or `failed` |

### Drive card UI elements (CDs)

- **Region badge**: always visible; "REGION: N" / "?" / "ALL".
- **Re-read region button**: visible only when ripping is stopped and no rip in progress.
- **Disc label**: `#{id} · {temp_name}` (tooltip shows volume_label + fingerprint).
- **Status pill**: Reading / Ripping / Not ripped / Failed / Dirty / Clean.
- **Method pill**: `cdparanoia` for all CD states except `queued`.
- **Working title input**: visible from detection onwards.
- **Save button**: greyed unless text edited and differs from saved name.
- **♫ button** (MbPopover): opens candidate list; disabled (read-only) when locked.
- **Cancel button**: visible during `status = ripping` or `building` only.

### CD Catalogue columns

| Column | Source |
|---|---|
| Status badge | disc_status (cancelled/error → "No Rip"; identified → "Identified"; mb_lookup_status → "No Match"/"Pending"/"MB Error"/"Unidentified") |
| CD column | disc_temp_name + disc_fingerprint |
| Album | album_title + album_artist |
| Tracks | titled_tracks / track_count |
| MusicBrainz | mb_lookup_status + mb_candidate_count |
| Ripped | disc_ripped_at + disc_rip_attempt_count |
| Quality badge | status-first: Failed (error), Not ripped (cancelled), Imported, Clean, ⚠ dirty |
| Actions | Re-identify (identified only), Retry lookup (mb error only), Delete |

### Identification queue (DataEditing tab)

CD rows appear when:
- `status NOT IN (queued, ripping, building, cancelled)`
- AND `album_title IS NULL` OR `name_confirmed = false`

Failed/error CDs **are** included. Cancelled CDs are excluded.

---

## 8. Inconsistencies with RIP_WORKFLOW_SPEC.md

### 1. CDs do not auto-requeue on reinsertion after error/dirty/cancelled (MAJOR)

**Spec** (§ Disc insertion and identity check):
> - Known disc, dirty or failed → auto-queue a new rip job (re-rip from start).
> - Known disc, cancelled → treat as dirty/failed: auto-queue a new rip job (rip from start).

**Code** (`ripper_service/main.py`, lines ~500–519): for CDs, when a completed disc
with `status = error`, `status = cancelled`, or `rip_quality = "dirty"` is reinserted,
the service updates `drive_id` and logs "awaiting user action". **No new RipJob is
created.** No auto-requeue.

DVDs do auto-requeue (a new RipJob is created on reinsertion of dirty/failed/cancelled
DVD discs).

**Impact**: a user who re-inserts a dirty or failed CD expecting it to automatically
re-rip will see the drive card show the disc as "awaiting user action" with its old
status (Dirty or Not ripped) and the Cancel button absent. The only way to trigger a
re-rip is to delete the disc record in CD Catalogue and then re-insert.

### 2. `building` status is listed as reachable for CDs in drive card spec

**Spec** (§ Drive card, Status pill):
> `status = ripping` or `building` → Ripping

**Code** (after commit 72a0bd2): CDs never enter `building` status. `_mark_cd_building()`
is now a log-only function; the WAV-move phase keeps `status = ripping`. The drive card
still handles `building` in its JSX (shows "Ripping" pill for both), so there is no
visible difference — but the spec's status table implies `building` is reachable for CDs.

### 3. Discogs fallback trigger and behaviour are not documented in the spec

The spec mentions MusicBrainz/Discogs candidates and the ♫ button but does not describe:
- When Discogs is triggered (fuzzy multi-disc MB match: `mb_medium_position is None AND
  mb_medium_count > 1`).
- That Discogs candidates are stored in `lookup_candidates` with `source = "discogs"`.
- That Discogs identification syncs `mb_medium_position`/`mb_medium_count` for tagging.

### 4. WAV retention and deletion policy is not in the spec

The spec does not describe:
- Raw WAVs at `cd_store/raw/{disc_id}/` and their lifecycle.
- Deletion after all FLAC encodes complete (`_cleanup_wavs_if_flac_complete()`).
- WAV retention when any track has `rip_quality = failed`.

### 5. `identifying` disc status not shown in drive card status table

**Spec** (§ Drive card, Status pill): lists queued, ripping/building, error/protected,
dirty, clean — but not `identifying`. The code (DriveStatus.jsx) falls through to the
clean/dirty pill check for `identifying` discs, so the displayed pill matches the
rip_quality, which is correct. The status is just not listed explicitly.

### 6. Identification queue includes `error` discs per spec; this is correctly implemented

This is NOT an inconsistency — just worth noting. Failed CD discs with `status = error`
appear in the Identification queue (consistent with the spec), even though they have no
WAV files and no encodes. They can be matched in CdIdentifyPanel; library generation
will skip them until they are re-ripped (at which point they retain their existing
album_title / track data).

### 7. No explicit path to clear `needs_rerip` for CDs after a successful re-rip

**Spec** mentions `needs_rerip` only implicitly (via re-rip UI). The code sets
`disc.needs_rerip = True` when any track comes back imperfect/failed. After a successful
re-rip, `disc.needs_rerip = any_bad` is recomputed at `_finish_cd_job()` — so a fully
clean re-rip clears it. A re-rip that is still dirty leaves it set. This is correct
but is not described in the spec.

### 8. No `encode_jobs.outcome` column for CDs in Drive Health tab

**Spec** (§ Drive Health tab, Data not shown):
> CDs: the drive health tab covers DVD rip jobs only. CD track rip quality is tracked
> in `cd_tracks.rip_quality` but drive-level CD stats are not yet aggregated here.

Correctly documented as not-yet-implemented. `rip_jobs.outcome` is populated for CD
jobs by `_finish_cd_job()` (set to `disc.rip_quality` = "clean"/"dirty") and
`_fail_cd_job()` (set to "failed"), but the Drive Health UI queries only DVD discs.
