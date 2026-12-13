# Rip Workflow Spec

This document is the source of truth for disc rip behaviour and drive card UI.
Changes to either must match what is described here.

---

## Workflow

### Disc insertion and identity check

1. Ripper detects media present. Reads `disc_fingerprint` (DVD: `ifo:<md5[:16]>` of
   VIDEO_TS.IFO with region byte zeroed; CD: CDDB-style hash) and `volume_label`
   (ISO 9660 Volume ID).

2. Fingerprint is looked up against existing `discs` rows:
   - **Unknown disc** → create new `Disc` row, queue rip job.
   - **Known disc, clean** → do nothing (eject or leave; no re-rip).
   - **Known disc, dirty or failed** → auto-queue a new rip job (re-rip from start).
   - **Known disc, cancelled** → treat as dirty/failed: auto-queue a new rip job (rip from start).

### DVD rip decision tree

```
Protected scan (HandBrakeCLI)?
├── YES (copy-protected)
│   └── MakeMKV
│       ├── success → Clean ISO  [method: MakeMKV · protected]
│       └── fail    → Failed     [method: MakeMKV · protected]
│           (no dvdbackup fallback for protected discs)
└── NO
    └── dvdbackup
        ├── clean success → build ISO → Clean   [method: dvdbackup]
        ├── dirty success → MakeMKV fallback?
        │   ├── configured → MakeMKV
        │   │   ├── success → Clean ISO          [method: MakeMKV · fallback]
        │   │   └── fail    → build ISO from
        │   │                 dirty dvdbackup content → Dirty  [method: dvdbackup]
        │   └── not configured → build ISO → Dirty             [method: dvdbackup]
        └── fail → MakeMKV fallback?
            ├── configured → MakeMKV
            │   ├── success → Clean ISO          [method: MakeMKV · fallback]
            │   └── fail    → Failed             [method: MakeMKV · fallback]
            └── not configured → Failed          [method: dvdbackup]
```

### CD rip workflow

#### Insertion and reinsertion

| Prior state | Action |
|---|---|
| **Unknown** | Create `Disc` (type=cd), `CDTrack` rows from TOC, `RipJob`. Trigger MB lookup. |
| **Active** (`queued`/`ripping`) | Update `disc.drive_id`. Re-trigger MB lookup if `mb_lookup_status ∈ {None, error}`. No new job. |
| **Clean** (all tracks good, `rip_quality = "clean"`) | Update `disc.drive_id`. No new job. |
| **Non-clean** (`rip_quality = "dirty"`, `status = error`, or `status = cancelled`) | Update `disc.drive_id`. Auto-queue new `RipJob` targeting non-good tracks. |

A "non-good" track is one with `rip_quality ∈ {imperfect, failed, None}`.  Good tracks are skipped;
their `rip_quality` is not changed.

#### MusicBrainz / Discogs lookup

Triggered on insertion of an unknown disc, and on reinsertion when `mb_lookup_status ∈ {None, error}`.
Runs in a background thread; never blocks the poll loop.

- MB lookup by disc ID (`musicbrainzngs`).  Each result stored as a `LookupCandidate` (source=musicbrainz).
- **Discogs fallback**: triggered automatically when MB returns results but `mb_medium_position is None AND
  mb_medium_count > 1` (fuzzy multi-disc match — MB found the album but could not confirm which disc in the
  set this physical disc is).  Each disc in the Discogs set stored as a separate `LookupCandidate`
  (source=discogs).  Discogs identification syncs `mb_medium_position`/`mb_medium_count` for tagging.
- HTTP backoff: `[0, 5, 15, 60]` s on 503/429/network errors.

#### Track rip loop

For each non-good `CDTrack` in ascending track order:

1. Run `cdparanoia` on that track.
2. Determine per-track outcome: `good` / `imperfect` / `failed`.
3. **Keep-best-result per track**: update `track.rip_quality` only if the new result is better than
   the stored one (`good > imperfect > failed > None`).
4. **Track failure does not abort the disc**: a timeout or non-zero exit marks that track `failed` and
   the loop continues with the next track.  `_fail_cd_job` is never called mid-loop.
5. After each track, WAV is moved to NFS: `cd_store/raw/{disc_id}/track{NN:02d}.wav`.

#### CD disc outcomes

Determined after all tracks in the loop have been attempted:

| Outcome | Condition | `disc.rip_quality` | `disc.status` |
|---|---|---|---|
| **Clean** | All tracks `good` | `"clean"` | `ripped` |
| **Dirty** | ≥1 track imperfect or failed; ≥1 track usable (good or imperfect) | `"dirty"` | `ripped` |
| **Failed** | All tracks `failed` — no usable audio | `None` | `error` |

`disc.status` is **always set to `ripped`** (or `error`) at rip completion.  The `identifying` status
is not used for CDs; unnamed discs appear in the Identification queue by virtue of
`album_title IS NULL OR name_confirmed = false`.

#### CD naming and name lock

- Working-title input and ♫ button are visible and usable from detection onwards (queued, ripping, ripped).
- **♫ pick always auto-saves** `temp_name` and sets `name_confirmed = true` immediately, regardless of
  whether the rip is complete.  No extra Save click required.
- **Typing + Save** works at any time.  Editing calls `PATCH unconfirm` (clears `name_confirmed`).
- **Name lock** = `name_confirmed = true` AND `status ∈ {ripped, encoding, done}`.
  At lock: for CDs there is no ISO to rename; the lock simply unblocks the encoder.

#### CD encodes

- One `EncodeJob` per enabled profile per `CDTrack`, created at rip completion.
- Gated on name lock: jobs are queued at rip completion but the encoder will not start them until locked.
- **Re-rip tracks** (tracks that were non-good and received a new rip result): prior encode jobs are
  invalidated (output files deleted), fresh encode jobs queued.
- **Skipped tracks** (already good, not re-ripped): existing encode jobs are untouched.

#### WAV lifecycle

Raw WAVs at `cd_store/raw/{disc_id}/` are deleted **per track** once that track's FLAC encode job
completes (`status = done`).  WAV deletion is not deferred to whole-disc completion; each track's WAV
is removed as soon as its FLAC is done, independent of other tracks.

If a track's FLAC encode was invalidated by a re-rip, the WAV is kept until the replacement FLAC
encode completes.

---

### Keep-best-result rule

When a re-rip fails (any path → `_fail_job`) **or is cancelled**:
- If `rip_quality = dirty` **and** the prior dirty ISO file still exists on disk
  → keep `status = ripped / rip_quality = dirty` (preserve the usable ISO).
- If `rip_quality = dirty` but no ISO file on disk
  → clear `rip_quality`, set `status = error`.
- If the rip was cancelled and no usable ISO exists
  → `status = cancelled` (see Cancelled outcome below).

### Cancelled outcome

A job is **cancelled** (not errored) when it is stopped for a reason unrelated to the
disc content itself:

- The disc is ejected or swapped before the job starts (Rules 1 & 2 in the safety rules).
- The user presses the **Cancel** button on the drive card while ripping.
- A rollback cancels a job whose disc is no longer in the drive (Rule 3).
- A fingerprint mismatch aborts the job at start (Rule 4).

**`rip_jobs.status = 'cancelled'`** (a distinct value, not `'error'`).

**`disc.status` after cancellation — keep-best-result applies:**
- If the disc already has a usable rip (`rip_quality IN ('clean','dirty')` and
  an ISO on disk) → keep disc status and ISO unchanged; only the job is cancelled.
- Otherwise → `disc.status = 'cancelled'`.

**Cancelled disc behaviour:**
- Shown as a grey **"Not ripped"** pill (same shade as the Clean / Queued chip, not red).
- Re-inserting a cancelled disc starts a fresh rip from the start (same as error/dirty).
- Does **not** appear in the Identification queue.
- **Excluded from all success/failure statistics** (Health, Audit, future Drive Health tab).

### Encode behaviour

Encode jobs are created at rip completion as now, but the encoder must not start a job
whose disc is not locked (`name_confirmed = false`). This applies to both DVDs and CDs.
Imported discs are always `name_confirmed = true` and unaffected.

At lock time (see Name lock below) for DVDs: the ISO in `dvd_store/raw/<disc_id>/` is
renamed to `{sanitised_temp_name}.iso` and `disc.raw_path` is updated. Only then may the
encoder start. Encode output folder names are fixed at encode-start time and never renamed.

For CDs there is no ISO to rename; the name lock simply unblocks the encoder.

A better re-rip (clean replaces dirty, or any re-rip succeeds): prior encode jobs are
invalidated (output files deleted), fresh encode jobs are queued.

---

## Drive Status controls

Three buttons sit in the control bar above the drive list.

### Start Ripping / Stop Ripping

A single toggle button labelled **"Start Ripping"** (ripping disabled) or **"Stop Ripping"** (ripping
enabled). Clicking it writes `ripping_enabled` to the DB and also clears any pending drain
(`ripping_draining = false`).

**Stop Ripping cancels all running rips immediately.** The API also sets
`stop_ripping_command = true`. The ripper, on its next 3-second poll, kills every running rip
tool process (dvdbackup, cdparanoia, makemkvcon) via SIGTERM/SIGKILL and sets each job to
`cancelled`. The disc follows the keep-best-result rule: if a usable ISO or WAV already exists
it stays `ripped`; otherwise it becomes `cancelled`. No new rip jobs start after Stop Ripping.

**Start Ripping** clears the `stop_ripping_command` flag (in case a previous Stop was never
consumed by the ripper) and re-enables ripping.

### Pause Ripping

A second button in the control bar.

| Condition | Label | Enabled |
|---|---|---|
| `ripping_enabled = false` | Pause Ripping | disabled |
| `ripping_enabled = true`, no rip running | Pause Ripping | disabled |
| `ripping_enabled = true`, ≥1 rip running | Pause Ripping | **enabled** |
| `ripping_draining = true` | Stopping… | **enabled** (amber border, tooltip: "Click to cancel the pause and keep ripping") |

**Behaviour when clicked** (enabled state):

1. Sets `ripping_draining = true` in the DB. Button label changes to **"Stopping…"** (amber
   border, still clickable — see Cancellation below).
2. The ripper service detects drain mode on its next 3-second poll and logs
   `"Ripping paused: waiting for N running rip(s)"`. No new rip jobs start.
3. Running rips continue to completion (clean, dirty, failed, or cancelled — all count).
4. When the last running rip finishes, the ripper sets `ripping_draining = false` and
   `ripping_enabled = false` automatically and logs `"Ripping stopped after pause"`.
5. The button returns to **"Pause Ripping"** greyed out (ripping is now disabled).

**Cancellation**: clicking the **"Stopping…"** button while draining sets `ripping_draining = false`
and logs `"Pause cancelled"`. Ripping continues; queued jobs can start again on the next poll. The
button returns to **"Pause Ripping"** (enabled if rips are still running). Pressing **Stop Ripping**
or **Start Ripping** also clears the drain flag — Stop Ripping behaves as it always did; Start
Ripping re-enables ripping without waiting.

**Persistence**: the drain state is stored in the `settings` table so it survives API and ripper
restarts. The ripper re-checks it on its first poll after a restart.

---

## Drive card

### Region badge and read action

A neutral grey **`REGION: N`** badge shows the **drive's** region setting (which disc
regions the drive can play). It is **always visible** on every drive card regardless of
whether a disc is inserted. When the drive region has not yet been read it shows
**`REGION: ?`**. When the drive is set to all eight regions (stored as `12345678`) it
shows **`REGION: ALL`**.

A small read-region button appears next to the badge **only when ripping is stopped**
(`ripping_enabled = false`) **and no rip is currently in progress on that drive**
(`disc.status` is not `ripping` or `building`). It is hidden while ripping is enabled, and
also hidden on any drive that still shows a rip in progress (e.g. in the brief window between
the user pressing Stop Ripping and the ripper killing the job).

- Label is **"Read region"** when the drive region is unknown, **"Reread Region"** when
  a region is already known.
- Disabled with tooltip "Insert a disc to read the drive region" when the drive is empty,
  because reading the drive region requires a disc to be present.
- While the pending action is in progress (`pending_action = read_region`) a **"Reading…"**
  label replaces the button (shown regardless of `ripping_enabled`).
- The button queues a `read_region` pending action picked up by the ripper service on its
  next poll; once the region is known the button returns to its normal (non-pending) state.

### Disc label

The disc line shows **`#<id> · <temp_name>`**. The `volume_label` and `disc_fingerprint`
appear in the tooltip on hover.

### Status pill

Three in-progress states use the same light-orange colour family:

- **Reading** — disc detected but identity not yet read (no Disc row exists yet, or fingerprint/label/TOC still being read by the ripper). No pill is shown at this point since there is no Disc record.
- **Queued** — Disc row exists and its rip job is queued (waiting for a free rip slot, or ripping is off/paused).
- **Ripping** — rip job has started (including protection pre-scan) through to completion.

| Disc state | Pill label | Colour |
|---|---|---|
| `status = queued` | Queued | light orange |
| `status = ripping` or `building` | Ripping | light orange |
| `status = error` or `protected` | Failed | light red |
| `rip_quality = dirty` (ripped/encoding/done) | Dirty | amber |
| clean ripped/encoding/done | Clean | light grey |

The **media-type badge** (DVD / CD) uses the same colour as the status pill beside it.

### Method pill

Shown for every state except `queued` (method not yet determined).
dvdbackup is **blue**; both MakeMKV variants are **green**.

`rip_method` is set to `"makemkv"` by `_set_rip_reason` as soon as a MakeMKV attempt
begins, so it persists on the disc even if MakeMKV fails. The pill condition is therefore:

| Condition | Pill label | Tooltip |
|---|---|---|
| `rip_method = makemkv` AND `rip_reason = protected` | MakeMKV · protected | "Disc is copy-protected; ripped with MakeMKV" |
| `rip_method = makemkv` AND `rip_reason = dirty` | MakeMKV · fallback | "dvdbackup reported read errors; re-ripped with MakeMKV" |
| `rip_method = makemkv` AND `rip_reason = dvdbackup_failed` | MakeMKV · fallback | "dvdbackup failed; re-ripped with MakeMKV" |
| `disc.type = cd` | cdparanoia | "Ripped with cdparanoia" |
| otherwise (DVD, no MakeMKV) | dvdbackup | "Ripped with dvdbackup" |

### Working-title input

The input is pre-filled with `disc.temp_name` if set, otherwise `disc.volume_label`.
The input and the ♫ button (CDs) are visible and usable from disc detection through
the entire rip (`queued`, `ripping`, `building`, …), not only after the rip completes.

**DVD states:**
- Input text unchanged, `name_confirmed = false` → **Confirm** button, active (blue).
- Input text edited (differs from saved name) → **Save** button, active (same blue).
  Editing also immediately unconfirms on the server (`name_confirmed = false`).
- After Confirm or Save (`name_confirmed = true`, input unchanged, rip not yet complete)
  → **Confirm** disabled/greyed. Stays greyed until text is edited again.

**CD states** (simpler — name is set via ♫ auto-save or typed then saved):
- Input text unchanged (or empty) → **Save** button disabled/greyed.
- Input text edited (differs from saved name) → **Save** button active (blue).
  Editing also immediately unconfirms on the server (`name_confirmed = false`).
- Picking a candidate from ♫ saves immediately (sets `temp_name` and
  `name_confirmed = true`) with no extra click. The Save button returns to greyed.
- After Save (`name_confirmed = true`, input unchanged) → **Save** disabled/greyed.

**Name lock** — when `name_confirmed = true` **AND** `status ∈ {ripped, encoding, done}`:
- Input becomes read-only; Save/Confirm button disabled; ♫ opens read-only (candidates
  visible but not selectable).
- At the moment of lock: for DVDs the ISO is renamed to `{sanitised_temp_name}.iso` and
  the encoder is unblocked; for CDs there is no rename — the lock simply unblocks the encoder.
- If the rip completes while the name is not confirmed (never confirmed, or an unsaved
  edit is pending): the user gets one final Save, after which it locks.

Same lock behaviour in the Identification queue for discs ejected unconfirmed.

### Action buttons

- **Cancel** (shown during `ripping` / `building` only).
- No other buttons on the drive card.

### Catalogue actions

Catalogues have no rip actions. The only action on a disc row is **Delete**.
Re-ripping happens by re-inserting the disc; the ripper service detects the
dirty/failed state and queues a new rip job automatically.

### Eject

Manual only — no auto-eject after rip completion.

---

## Identification order

Identification is a two-step process for ripped discs. Imported discs skip step 1.

### Identification queue membership

The queue contains every disc row where:
- Status is **not** one of: `queued`, `ripping`, `building`, `cancelled`.
- AND the disc is unmatched (`catalog_id IS NULL` for DVD, `album_title IS NULL` for
  CD) or its name is not yet confirmed.

**Failed discs (`error`, `protected`) are included.** A matched failed disc has no ISO,
so library generation skips it, no encode jobs are created, and "never ripped" / missing
title reports still count it as missing. When the disc is later re-ripped successfully it
keeps its catalog match and proceeds to encode as normal.

Failed discs show a red **"Failed"** pill in the queue so they stand out. Discs with no
temp\_name fall back to `volume_label`, then `disc_<id>` for display.

**Cancelled discs are excluded** (shown as "Not ripped"; re-inserting the disc starts a
fresh rip with no existing catalog match).

The **DVDs Unmatched** / **CDs Unidentified** counts on the Health tab equal the number
of DVD / CD rows in the identification queue.

### Step 1 — Name confirmation (ripped discs only)

The working title must be confirmed and locked before encodes start. Applies to both
DVDs and CDs.

- **On the drive card** while the disc is still inserted: Save triggers the lock (if the
  rip is complete). CDs also show the ♫ button (MusicBrainz/Discogs candidates); picking
  a candidate auto-saves and locks immediately if the rip is complete.
- **In the Identification tab** if the disc was ejected before confirmation:
  appears flagged "Name not confirmed"; the same input + ♫ + Save + lock
  behaviour is available.

Imported ISOs are pre-confirmed (`name_confirmed = true`) because their name is
derived from the ISO filename and there is no drive card to confirm on.

### Step 2 — Catalogue match

After name lock (or for imported discs, immediately), the disc appears in the
Identification tab with an **Identify** button:

- **DVDs**: opens DvdIdentifyPanel to match to a My Movies catalog entry
  (`catalog_id`).
- **CDs**: opens CdIdentifyPanel to confirm the MusicBrainz/Discogs match
  (`album_title`, `album_artist`, tracklist).

Discs already matched (`catalog_id IS NOT NULL` for DVD, `album_title IS NOT NULL`
for CD) do not appear in the queue.

---

## Rip job safety rules

A rip job may only run against the disc it was created for.  Four rules enforce
this invariant:

### Rule 1 — drive-association check at job start

Before `start_eligible_rip_jobs` promotes a queued job to running it verifies
`disc.drive_id == rip_job.drive_id`.  If the disc's `drive_id` is `None` (ejected)
or points to a different drive, the job is set to `cancelled`; `disc.status` follows
the keep-best-result rule (cancelled if no usable ISO).

### Rule 2 — cancel queued jobs on ejection

When the main detection loop detects that a disc has been removed from a drive it
cancels any queued (not-yet-started) jobs for that disc before committing the
`drive_id = NULL` update.  Cancelled jobs are set to `status = cancelled`.  Disc
status follows the keep-best-result rule.

### Rule 3 — cancel rather than re-queue if disc ejected during rollback

When a running job is rolled back (ripper stopped, tray opened, `max_rippers`
reduced) the rollback checks whether the disc is still physically in the drive
(`disc.drive_id IS NOT NULL`).

- **Still in drive** → job and disc reset to `queued` as before.
- **Not in drive** → job set to `cancelled`; disc follows keep-best-result rule.

### Rule 4 — fingerprint check at the moment of ripping

At the very start of `_run_job` (DVD) and `_run_cd_job` (CD), before any
filesystem I/O, the service reads the actual disc fingerprint from the hardware
(`compute_dvd_id` / `read_table_of_contents`) and compares it to
`disc.disc_fingerprint`.

A definite mismatch (both sides non-`None` and unequal) → job set to `cancelled`;
`disc.status` reset to `cancelled` (keep-best-result applies); rip does **not** proceed.

If either fingerprint is `None` (computation failed or not yet stored) the check
is skipped and the rip proceeds — an inconclusive check never blocks a rip.

---

---

## Drive Health tab

Read-only statistics tab showing per-drive rip quality and cross-drive retry analysis.
Each app deployment shows only its own environment's drives (filtered by `drives.env`
matching the server's `DISCRIPPER_ENV`). No env toggle — the app always shows itself.

### Per-job outcome columns on `rip_jobs`

The Drive Health tab is based on first-class columns added in migration 0036:

| Column | Values | Populated by |
|---|---|---|
| `outcome` | `clean / dirty / failed / cancelled / imported` | Ripper service at job completion; backfill script for historical rows |
| `dvdbackup_outcome` | `clean / dirty / timed_out / failed / not_run / unknown` | Ripper service at job completion |
| `makemkv_outcome` | `clean / failed / not_run / unknown` | Ripper service at job completion |
| `dvdbackup_seconds` | float, nullable | Time from job start to MakeMKV fallback (or job end), null if dvdbackup not run |
| `makemkv_seconds` | float, nullable | Time from MakeMKV start to job end, null if MakeMKV not run |
| `iso_size_bytes` | bigint, nullable | `os.path.getsize(iso_path)` on job completion, null for failed or CD jobs |

**`outcome`** is the job-level result, independent of `disc.rip_quality` (the disc's
current best result). A disc that failed on drive A and later ripped clean on drive B
shows `outcome = failed` on the first job and `outcome = clean` on the second.

**Backfill**: run `python3 scripts/backfill_rip_job_outcomes.py` once per environment
to populate historical jobs as far as the `rip_log_events` record allows.  Jobs that
cannot be determined get `outcome = unknown` and are excluded from count totals (but
still increment `total_attempts`).  Imported discs get `outcome = imported` and are
excluded from all counts and rates.  Use `--fix-imports` to correct rows that were
already backfilled before this logic was added.

### Per-drive statistics

Each drive card shows:

| Metric | Source | Notes |
|---|---|---|
| Total attempts | `rip_jobs WHERE outcome NOT IN ('cancelled', 'imported')` | Cancelled and imported excluded everywhere |
| Clean | `rip_jobs.outcome = clean` | |
| Dirty | `rip_jobs.outcome = dirty` | |
| Failed | `rip_jobs.outcome = failed` | |
| Timed out | `rip_jobs.dvdbackup_outcome = timed_out` | First-class field; not double-counted against Clean |
| Success rate | `(clean + dirty) / total_attempts` | |
| Avg dvdbackup time | `AVG(dvdbackup_seconds)` WHERE `outcome = clean AND dvdbackup_outcome = clean` | |
| Avg MakeMKV time | `AVG(makemkv_seconds)` WHERE `outcome = clean AND makemkv_outcome = clean` | |
| dvdbackup read speed | `AVG(iso_size_bytes / 1 MiB / dvdbackup_seconds)` for clean dvdbackup jobs | Null until `iso_size_bytes` is populated |
| MakeMKV read speed | `AVG(iso_size_bytes / 1 MiB / makemkv_seconds)` for clean MakeMKV jobs | Null until `iso_size_bytes` is populated |
| Last 10 outcomes | Most-recent 10 jobs with `outcome IN (clean, dirty, failed)` | Colour-coded strip, newest first |
| Failed here, OK elsewhere | Discs with `outcome IN (dirty, failed)` on this drive AND a later `outcome = clean` job on another drive | Strongest signal of a hardware problem |

### Highlighting

A drive is highlighted (amber left border + ⚠ icon) when:
- It has ≥ 5 attempts, **and**
- Its success rate is ≥ 15 percentage points below the fleet average (computed
  over all drives with ≥ 5 attempts on that env).

No highlighting when there is only one drive (no comparison is possible).

### Cross-drive retries

A table of discs with `outcome IN (dirty, failed)` on one drive that later had
`outcome = clean` on a different drive. One row per disc (most recent failure shown).
Columns: disc title, failed drive, failure date, success drive, success date.

The per-drive "Failed here, OK elsewhere" count tallies the same set of discs
grouped by the failing drive.

### Data not shown

- **CDs**: the drive health tab covers DVD rip jobs only. CD track rip quality
  is tracked in `cd_tracks.rip_quality` but drive-level CD stats are not yet
  aggregated here.
- **encode jobs**: not drive-specific; use the Health tab encode counters.
- **cancelled jobs**: excluded from all counts and rates.
- **imported discs**: jobs with `outcome = imported` are excluded from all counts and
  rates — they were never ripped through a physical drive.
- **deleted discs**: deleting a disc sets `rip_jobs.disc_id = NULL` (FK is ON DELETE
  SET NULL). The rip_job rows are kept with their `drive_id`, `outcome`, and timing
  data intact, so Drive Health counts are not affected by disc deletes.

---

---

## Rescue tab

The Rescue tab is available when ripping is stopped and exactly one disc is in a drive
with a dirty, failed, or rescued rip quality.

### ddrescue actions

| Action | Command | Description |
|---|---|---|
| **Run ddrescue** | `ddrescue -b 2048 -n --mapfile-interval=10 <dev> <img> <map>` (pass 1)<br>`ddrescue -b 2048 -d -r0 --mapfile-interval=10 <dev> <img> <map>` (pass 2) | CSS unlock via MakeMKV, then fast copy (pass 1) followed by scrape with no retries (pass 2). Creates or resumes from the mapfile. |
| **Retry Bad Sectors** | `ddrescue -b 2048 -d -r3 --mapfile-interval=10 <dev> <img> <map>` | Single pass retrying bad sectors up to 3 times each. Requires an existing mapfile from a prior ddrescue run. |
| **Make ISO & Replace** | Decrypts via MakeMKV, verifies fingerprint, copies to datastore, queues encodes. | Requires a completed ddrescue image. |
| **Clear Rescue Files** | Deletes the per-disc work folder. | Shows an in-page confirmation dialog with the image size and disc name. |

`ddrescue_unreadable_bytes` (total − rescued bytes from the final mapfile) is recorded
on run completion, failure, **and cancellation** so drive pills always show the real figure.

### Phase label

The phase label is derived from the mapfile status line character:

| Char | Label |
|---|---|
| `?` | Copying |
| `*` | Trimming |
| `/` | Scraping |
| `-` | Retrying |
| `+` | Finished |

### Keep-best for rescue

When comparing a new pipeline rip against a rescue ISO, the comparison uses the
ddrescue run that actually produced the installed ISO (via `make_iso_and_replace`),
not the most-recent ddrescue run.  This prevents a later ddrescue attempt with a
lower unreadable figure (that was never installed) from blocking a pipeline rip
that is better than the installed rescue ISO.

---

## What is not in the spec

The following do not exist and must not be added without updating this document:

- Additional DiscStatus values used for display logic
- Status pills beyond Reading / Ripping / Clean / Dirty / Failed
- Method pills beyond the three listed above
- Buttons on the drive card beyond Cancel
- Auto-eject after rip completion
- Additional badges on the drive card beyond the region badge
- Rip actions (Retry Rip or similar) in any catalogue view
