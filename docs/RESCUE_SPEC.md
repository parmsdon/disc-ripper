# Rescue Tab — Specification

> Status: **Draft** — not yet implemented.  
> Scope: DEV-only rescue workflow + minimal PROD import extension.

---

## 1. Overview

The Rescue tab provides a last-resort recovery path for discs that the normal ripping
pipeline could not read cleanly.  All rescue work (the slow, destructive, multi-hour
ddrescue passes) happens in DEV, using the rescue drive attached there.  PROD changes
are intentionally minimal: a fingerprint-aware legacy import path and a new `"rescue"`
rip-quality value.  No cross-environment copying, no new services, no changes to the
normal DVD or CD pipelines.

---

## 2. DEV — Rescue Tab

### 2.1 Rescue drive

The rescue drive is the **first drive in the dev config** (`drives[0]`), read from
`config/dev.yaml` at runtime.  It must never be hard-coded.  If the dev config has no
drives (`drives: []`), the tab is disabled with the reason "No rescue drive configured".

### 2.2 Tab enable / disable

The tab is enabled only when **both** conditions hold simultaneously:

| Condition | Detail |
|-----------|--------|
| Dev ripping is stopped | `ripping_enabled = false` in the `settings` table |
| A rescue-eligible disc is in the rescue drive | The disc in `drives[0]` has been fingerprinted **and** that fingerprint matches a `Disc` row in the DEV database with `status ∈ {error, ripped}` **and** `rip_quality ∈ {NULL, "dirty"}` — i.e. the disc has already been attempted by the normal pipeline and produced a failure or a dirty result |

If either condition fails, the tab renders in a greyed-out state.  The hover tooltip
shows a short human-readable reason, e.g.:

- "Start a rescue session by stopping ripping first."
- "No disc in rescue drive."
- "Disc in rescue drive has not been attempted by the normal pipeline yet."
- "Disc in rescue drive is already clean — no rescue needed."

The tab re-evaluates on every normal poll cycle (3 s).  It disables again as soon as
the disc is ejected **or** ripping is re-enabled.

### 2.3 Tab content when enabled

When enabled, the top of the tab shows the **disc's DEV record**:

- Working title (`temp_name`) and My Movies match title + year (if any).
- Last failure details: `disc.error_message`, last `rip_log_events` entry for this
  disc, `rip_quality` ("Dirty" or "Failed").
- Full path of the rescue work folder for this disc (see §2.5), even if no rescue
  output exists yet.

Nothing rescue-related appears in any other tab.

### 2.4 Rescue actions

Four actions are available, each running one external tool against the rescue drive.
Only one action may run at a time.

#### Action 1 — MakeMKV direct backup

Run `makemkvcon backup --decrypt disc:N /path/to/rescue-work/<disc>/` where `N` is
determined by scanning which MakeMKV device index corresponds to `drives[0].device_path`.

The result is a decrypted ISO written directly to the rescue work folder.  Use this
first; it is the fastest path and handles most CSS-protected discs.

#### Action 2 — ddrescue raw image

Run `ddrescue -n -r 3 /dev/<drive> /path/to/rescue-work/<disc>/<disc>.img /path/to/rescue-work/<disc>/<disc>.map`

Flags: `-n` (no-scrape first pass), `-r 3` (up to 3 retries on bad sectors).  The
mapfile (`<disc>.map`) is **always preserved** so subsequent runs resume from where the
previous one stopped.  Subsequent manual runs (e.g. with `-d -r 1`) are the user's
responsibility outside the UI.

#### Action 3 — MakeMKV from ddrescue image

Run `makemkvcon backup --decrypt iso:/path/to/rescue-work/<disc>/<disc>.img /path/to/rescue-work/<disc>/`

Requires that Action 2 has been run at least once (the `.img` file must exist).  The
button is greyed with "Run ddrescue first" if the image is absent.

#### Action 4 — Eject

Eject the disc from the rescue drive (`eject /dev/<drive>`).  Disables the tab until a
new eligible disc is inserted.

### 2.5 Live output pane

Every action (1–3) streams **raw stdout + stderr** as the tool produces it, displayed
in a scrolling pre-formatted text pane.  No progress parsing, no percentage bar, no ETA.

**No timeout of any kind.**  Actions run until the tool exits or the user cancels.

A **Cancel** button is always visible while an action is running.  Clicking it sends
`SIGTERM` to the tool process (5 s grace period, then `SIGKILL`), exactly like
`_terminate_process` in `job_rollback.py`.  For ddrescue, the mapfile is preserved on
cancel so the run can be resumed later (Action 2 always resumes via the existing map).

### 2.6 Output naming and location

**Rescue work folder root:** configured as `storage.rescue_dir` in `dev.yaml`, e.g.
`/mnt/datastoredev/rescue_work/`.  It must exist before the tab is used; the app does
not create it.

**Per-disc subfolder:** `<rescue_dir>/<disc_id>-<safe_fingerprint>/` where
`safe_fingerprint` is the disc's `disc_fingerprint` with `:` replaced by `_` and any
other filesystem-unsafe characters stripped.

**Finished ISO name:** `<Title> [<Year>] (<safe_fingerprint>).iso`

- `Title` and `Year` come from the My Movies catalog match (if one exists); otherwise
  `Title = disc.temp_name` and `Year` is omitted.
- `safe_fingerprint` is computed the same way as the subfolder component.
- Example: `Monsters vs. Aliens [2009] (ifo_a3f7c2d1).iso`

The page shows the full absolute path to the ISO after each action completes.

**The user copies the finished ISO to PROD `dvd_store/legacy/` manually.**  The app
performs no cross-environment file transfer.

### 2.7 Cleanup

Rescue work folders, raw images, and mapfiles are **kept indefinitely** until the user
clears them.  The UI shows a "Clear rescue files" button per disc that removes the
entire per-disc subfolder.  There is no automatic expiry.

The rescue work folder is entirely separate from the normal datastore layout
(`dvd_store/`, `cd_store/`, `scratch/`) and must not be touched by any other service
or script.

### 2.8 Logging (DEV)

All rescue actions write events to `rip_log_events` in DEV, using the existing schema
(`disc_id`, `drive_label`, `working_title`, `event_type`, `outcome`, `elapsed_seconds`,
`detail`).

New `event_type` values:

| event_type | When written | `outcome` | `detail` |
|---|---|---|---|
| `rescue_started` | Action begins | method name: `"makemkv_direct"` / `"ddrescue"` / `"makemkv_from_image"` | — |
| `rescue_completed` | Tool exits 0 | same as above | ISO path (relative to datastore root) |
| `rescue_cancelled` | User cancels | same as above | elapsed seconds at cancel |
| `rescue_failed` | Tool exits non-zero | same as above | last line of stderr (≤ 300 chars) |

---

## 3. PROD — Minimal Changes

### 3.1 Fingerprint-aware legacy import

The existing bulk import path (`scripts/bulk_import.py` + the UI "Import Legacy ISO"
action) is extended with optional fingerprint matching.  All existing behaviour for
files **without** a fingerprint in the filename is unchanged.

**Detection:** a filename matches the rescue naming convention if it contains a
parenthesised token that looks like a fingerprint, e.g.:

```
Monsters vs. Aliens [2009] (ifo_a3f7c2d1).iso
```

The token is recognised by the regex `\(([a-zA-Z0-9_]{6,})\)` immediately before
`.iso`.  Underscores in the token are converted back to `:` to reconstruct the
canonical fingerprint (`ifo_a3f7c2d1` → `ifo:a3f7c2d1`).

**Fingerprint verification:** compute the ISO's own fingerprint using `compute_dvd_id`.
If it differs from the fingerprint extracted from the filename, **refuse the import**
and log a reason:

```
Skipped <filename>: filename fingerprint ifo:a3f7c2d1 does not match
computed fingerprint ifo:b8e9f001 — file may be corrupted or mislabelled.
```

**Disc matching:** if fingerprints agree, search PROD `discs` for an existing row with
`disc_fingerprint = <computed_fingerprint>`.

| Existing disc status / quality | Action |
|---|---|
| `status ∈ {queued}` and `rip_quality IS NULL` (Unripped — never attempted) | Import into this disc record (see §3.2) |
| `status = error` (Failed) | Import into this disc record (see §3.2) |
| `status = ripped` and `rip_quality = "dirty"` (Dirty) | Import into this disc record, replacing old ISO and encodes (see §3.3) |
| Any other status (`ripped/clean`, `protected`, `cancelled`, `done`, `encoding`, `identifying`) | Skip with logged reason: "Disc #N already has status <X> — rescue import skipped" |
| No matching disc found | Skip with logged reason: "No disc with fingerprint <fp> found in PROD — rescue import skipped" |

A file without a fingerprint token in its name behaves exactly as today (create a new
disc row with `imported = true`, no fingerprint matching).

### 3.2 Importing into an existing disc record

When importing into a matched disc (Unripped, Failed, or Dirty with replacement):

- Copy the ISO into `dvd_store/raw/<disc_id>/` (same layout as a normal rip).
- Set on the existing `Disc` row:
  - `raw_path` = new ISO path (relative to datastore root)
  - `rip_quality` = `"rescue"` (new value — see §3.4)
  - `imported` = `true`
  - `imported_filename` = original filename
  - `status` = `ripped`
  - `error_message` = `NULL`
  - `rip_method` = `NULL` (rescue ISOs are not produced by dvdbackup or makemkv in the
    normal sense; leave the field unset)
  - `needs_rerip` = `false`
- Do **not** create a new `Disc` row.
- Do **not** clear `disc_fingerprint`, `temp_name`, `catalog_id`, or any identification data.

### 3.3 Dirty disc replacement

For a matched disc with `rip_quality = "dirty"`:

Before importing, **remove** all existing encodes and the old ISO:

1. Cancel or invalidate all `EncodeJob` rows for this disc (same logic as
   `invalidate_encode_jobs_for_rerip`).
2. Delete the ISO file at `disc.raw_path` (the old dirty ISO).
3. Proceed with §3.2.
4. After import, queue new encode jobs as normal (`create_encode_jobs`).

For Failed discs (no prior ISO), steps 1–2 are skipped (nothing to remove).

For Unripped discs, steps 1–2 are skipped.

### 3.4 New `"rescue"` rip quality value

Add `"rescue"` as a valid value for `Disc.rip_quality` (a plain `String` column; no
enum migration required).

**Catalogue display (PROD DVD Catalogue):**

- Type pill: existing "Matched" / "Unmatched Rip" logic unchanged.
- Quality badge: `◇ Rescue` in a distinct colour (suggest amber-orange, similar to the
  existing Dirty badge but visually distinct).
- Filter: a new "Rescue" button in the Quality filter row, alongside Clean / Dirty /
  Failed / Legacy.

**Re-rip logic:** a disc with `rip_quality = "rescue"` is treated the same as `"dirty"`
for the purpose of re-insertion detection: if the same disc is inserted again,
`would_rerip = True`, and a new rip job is queued automatically.

### 3.5 Regression tests to add

| Test | Suite | What it asserts |
|---|---|---|
| `test_rescue_import_into_failed_disc` | DVD | Import with matching fingerprint into a `status=error` disc → disc becomes `ripped/rescue`, `imported=true`, ISO path set |
| `test_rescue_import_into_unripped_disc` | DVD | Import into a `status=queued/rip_quality=NULL` disc → same result |
| `test_rescue_import_into_dirty_disc_replaces_iso` | DVD | Import into a `rip_quality=dirty` disc → old encode jobs invalidated, old ISO removed, new ISO imported, encodes queued |
| `test_rescue_import_fingerprint_mismatch_refused` | DVD | Filename fingerprint ≠ computed fingerprint → import refused, logged, no disc row changed |
| `test_rescue_import_no_matching_disc_skipped` | DVD | Fingerprint not in DB → skipped with log |
| `test_rescue_import_clean_disc_skipped` | DVD | `rip_quality=clean` → skipped with log |
| `test_rescue_quality_triggers_rerip_on_reinsertion` | DVD | `rip_quality=rescue` → `would_rerip=True` on `_find_existing_disc` |
| `test_rescue_no_fingerprint_behaves_as_before` | DVD | Filename without fingerprint token → existing import path unchanged |

---

## 4. Out of Scope (noted for future reference)

- A `"unrecoverable"` disc status for discs that failed rescue and should not be
  retried.  Would require a new `DiscStatus` enum value and catalogue treatment.
- Manually reverting a rescued disc back to `error` status after reviewing the ISO.
- Automated cross-environment transfer (copying the ISO from DEV to PROD directly).
- Rescue of CDs — ddrescue and MakeMKV are DVD/Blu-ray tools; imperfect CD tracks are
  handled by cdparanoia re-rip.
- Blu-ray support (future; would use `makemkvcon` with a Blu-ray device).

---

## 5. Open Questions

1. **ddrescue flags**: Should the UI expose a "scrape" mode toggle (omit `-n`, add `-d`)
   for a second-pass run after the initial no-scrape pass?  Or should the user be
   expected to run follow-up passes manually from the terminal using the preserved mapfile?

2. **Rescue drive fingerprint detection**: The current normal pipeline computes
   `compute_dvd_id` after a full rip (or at insertion time for dedup).  For the rescue
   tab's enable/disable check, we need the fingerprint before ripping.  Should
   fingerprint computation run on a short background poll (every 3 s alongside the main
   poll), or should there be an explicit "Read disc" button the user clicks after
   inserting the disc?

3. **Multiple rescue drives**: The spec anchors to `drives[0]`.  Should there be a
   config flag (`rescue_drive_label: "Drive 2"`) to designate any named drive as the
   rescue drive, decoupled from its position in the list?

4. **ddrescue image size**: Raw images for dual-layer DVDs are ~8 GB.  Should the UI
   show available free space in the rescue work folder before starting Action 2, and
   warn (not block) if space is low?

5. **Partial rescue ISO**: If ddrescue completes with unrecovered sectors (non-zero in
   the mapfile), MakeMKV (Action 3) may still produce a playable ISO.  Should the
   quality value be `"rescue"` regardless, or should the import path distinguish
   between a fully-recovered and a partially-recovered image (e.g. `"rescue_partial"`)?

6. **PROD import UI vs. script-only**: Should fingerprint-aware import be available via
   a new UI action on the PROD DVD Catalogue (a drag-and-drop or file-pick for a single
   ISO), or only via the existing `bulk_import.py` script run manually by the operator?

7. **Rescue work folder on NFS**: If `rescue_dir` is on NFS, long ddrescue runs crossing
   an NFS hiccup may produce a corrupt mapfile.  Should `rescue_dir` be on local
   scratch instead, with the finished ISO then moved to NFS after Action 1 or 3?
