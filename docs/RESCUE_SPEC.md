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

The rescue drive is the **first active drive with `env = 'dev'` in the `drives` table,
ordered by `id`** (i.e. the first drive registered for the dev environment).  This is
consistent with "drives[0] in `config/dev.yaml`" because `seed.py` inserts drives in
config order.

The table is used instead of the config file so that the API machine (ripperdev, which
runs with `drives: []` in its own config) resolves the same drive row as the ripper
machine (rimmer, which seeded the row).  Hard-coding a device path is never acceptable.

If no active drive with `env = 'dev'` exists in the table, the tab is disabled with the
reason "No rescue drive configured."

### 2.2 Tab enable / disable

The tab is enabled only when **both** conditions hold simultaneously:

| Condition | Detail |
|-----------|--------|
| Dev ripping is stopped | `ripping_enabled = false` in the `settings` table |
| A rescue-eligible disc is in the rescue drive | The disc in the rescue drive (§2.1) has been fingerprinted **and** its **most recent completed `RipJob`** (status `done` or `error`) has `outcome = "failed"` or `outcome = "dirty"` |

> **Eligibility rule:** A disc is eligible if and only if its most recently-completed rip job has `outcome IN ("failed", "dirty")`.  Discs whose last job was `"clean"`, `"rescue"`, or `"cancelled"`, and discs with no completed jobs, are not eligible.  This check is intentionally independent of `disc.status`.

#### Disabled tab behaviour

When conditions are not met, the **tab link itself** is replaced by an unclickable,
greyed-out element.  There is no disabled-state page content — the tab is simply not
selectable.  A hover tooltip on the element shows the reason (see check order below).

If the user is already on the Rescue tab when it becomes disabled, the UI automatically
navigates them to Drive Status.

**Exception:** while any `rescue_run` row has `status IN ("pending", "running")`, the
tab remains enabled regardless of all other conditions, so the user can always watch the
running action and cancel it.

The tab re-evaluates every 2 s.

#### Tooltip reason check order

The first failing check in this sequence is what the tooltip shows:

0. **rescue_dir missing** — `storage.rescue_dir not configured on ripper — set it in dev.yaml on rimmer`.
   Must be set in `config/dev.yaml` on the **ripper machine** (rimmer).  The ripper reports
   whether it is set and exists via the `ripper_rescue_dir` DB Setting, updated each poll.
   The API reads this Setting — it does **not** inspect its own config for rescue_dir.
   Log content is served from the DB `run.log` tail only; no log files are read by the API.
1. **Ripping running** — "Start a rescue session by stopping ripping first."
2. **No rescue drive** — "No rescue drive configured."
3. **No disc** — "No disc in rescue drive."
4. **Not attempted** — "Disc in rescue drive has not been attempted by the normal pipeline yet."
   (This also covers the intermediate "not yet fingerprinted" state.)
5. **Not failed/dirty** — "Disc in rescue drive is already clean — no rescue needed."

#### Collision guard

While any `rescue_run` row has `status IN ("pending", "running")`:
- `PUT /api/settings/ripping-enabled` with `ripping_enabled: true` returns HTTP 409.
- `start_eligible_rip_jobs` skips any queued rip job for the rescue drive.

### 2.3 Tab content when enabled

When enabled, the top of the tab shows the **disc's DEV record**:

- Working title (`temp_name`) and My Movies match title + year (if any).
- Last failure details: `disc.error_message`, last `rip_log_events` entry for this
  disc, `rip_quality` ("Dirty" or "Failed").
- Full path of the rescue work folder for this disc (see §2.5), even if no rescue
  output exists yet.

Nothing rescue-related appears in any other tab.

### 2.4 Rescue actions

Four actions are available, each running one or more external tools against the rescue
drive.  Only one action may run at a time.

#### Action 1 — MakeMKV direct backup

**Try this first.**  It is the fastest path and handles most CSS-protected discs without
needing a raw image.

Steps (run sequentially with no timeout):

1. Run `makemkvcon backup --decrypt disc:N <tmp_iso>` where `N` is determined by
   scanning which MakeMKV device index corresponds to `drives[0].device_path`
   (reuse `find_disc_index` from `makemkv_worker.py`).  `<tmp_iso>` is a temporary
   file `makemkv_tmp_<run_id>.iso` inside the per-disc rescue work folder.
   MakeMKV v2.0 writes the ISO directly to this path.

2. On success, rename `<tmp_iso>` to the final ISO name (see §2.6).  No mkisofs step.

Any stale `makemkv_tmp_*.iso` files from prior runs are removed before starting.

The resulting file is a standard `.iso` image.

#### Action 2 — ddrescue raw image

**Use this when Action 1 fails.**  CSS discs need the drive authenticated before
ddrescue can read the scrambled sectors; if the disc is CSS-protected, run Action 1
first to authenticate the drive, then run Action 2.

A single button runs **two passes** against the same mapfile:

**Pass 1** (fast, no-scrape):
```
ddrescue -n <device> <disc>.img <disc>.map
```

**Pass 2** (slow scrape, up to 3 retries on bad sectors):
```
ddrescue -d -r3 <device> <disc>.img <disc>.map
```

Both passes run to completion without a time limit, back-to-back in a single action.
The mapfile (`<disc>.map`) is the persistent state for this disc.  It is **always
preserved** on completion, failure, or cancel, so re-clicking the button resumes from
where the previous run left off (ddrescue reads the existing mapfile automatically).

The UI shows free space available in the rescue work folder before starting this action.
If space is below 10 GB, a warning is displayed; the user can proceed anyway.

#### Action 3 — MakeMKV from ddrescue image

**Use this after Action 2** to decrypt the raw image.

The button is greyed with "Run ddrescue first" if `<disc>.img` does not exist.

Steps (run sequentially with no timeout):

1. Run `makemkvcon backup --decrypt iso:<disc>.img <tmp_iso>` where `<tmp_iso>` is
   `makemkv_tmp_<run_id>.iso` inside the per-disc rescue work folder.
   MakeMKV v2.0 writes the ISO directly to this path.

2. On success, rename `<tmp_iso>` to the final ISO name (see §2.6).  No mkisofs step.

The raw `.img` file and `.map` file are **not removed** after Action 3 succeeds.

#### Action 4 — Eject

Eject the disc from the rescue drive (`eject /dev/<drive>`).  Disables the tab until a
new eligible disc is inserted.

### 2.5 Live output pane

Every action (1–3) streams **raw stdout + stderr** as the tool produces it, displayed
in a scrolling pre-formatted text pane.  No progress parsing, no percentage bar, no ETA.

**No timeout of any kind.**  Actions run until all tool steps exit or the user cancels.

A **Cancel** button is always visible while an action is running.  Clicking it sends
`SIGTERM` to the current tool process (5 s grace period, then `SIGKILL`), exactly like
`_terminate_process` in `job_rollback.py`.  The mapfile is preserved on cancel so the
ddrescue run can be resumed later.

Next to the Cancel button, the **current size of the primary output file** is shown
(e.g. "3.42 GB"), updated each status poll.  For Actions 1 and 3, the growing `.iso`
file is used; for Action 2, the ddrescue `.img` file.  The size is read from
`rescue_runs.output_bytes` (updated by the ripper every ~2 s via file `stat()` — no
tool-output parsing).  The final size remains visible after the run completes.

#### Log architecture

- **On disk:** full raw stdout+stderr written to `<rescue_dir>/<disc_id>-<safe_fp>/run_<run_id>.log`.  This file is the authoritative record and is never truncated.
- **In DB:** `rescue_runs.log` holds the last 50 KB of *CR-processed* output (carriage returns collapsed — `\r` overwrites are resolved to their final value, so the pane never floods with thousands of intermediate progress lines).  Updated every ~2 seconds while a tool runs.
- **UI fetch:** the UI polls `GET /api/rescue/log?run_id=N&offset=M`, which reads from the raw log file and returns new bytes since offset `M`.  The UI processes `\r` characters in JavaScript before display.  This is incremental: only the delta is transferred on each poll, not the whole log.

#### Fingerprint verification

After Actions 1 and 3 produce a finished ISO (after the rename to the final name), `compute_dvd_id` is run against it.
If the computed fingerprint does not match `disc.disc_fingerprint`, a prominent
warning is shown in the tab:

> ⚠ Fingerprint mismatch — prod import will refuse this ISO  
> Disc fingerprint: `ifo:8c690a14d030a797`  
> ISO fingerprint: `ifo:b8e9f001b2c3d4e5`

The mismatch is also written to `rescue_runs.fingerprint_mismatch = true` and logged to the log file.

#### Startup cleanup

When the ripper service starts, any `rescue_runs` row with `status = "running"` is
immediately marked `status = "interrupted"`.  The raw image and mapfile are preserved, so
the user can re-click the ddrescue button to resume from where it left off (ddrescue reads its mapfile automatically).

### 2.6 Output naming and location

**Rescue work folder root:** configured as `storage.rescue_dir` in `dev.yaml`
(e.g. `/projects/dvd_rescue_work`).  This path is on **local disk on the ripper
machine** — not NFS — to avoid mapfile corruption if the network drops during a
multi-hour ddrescue pass.  The directory must exist before the tab is used; the
app does not create it.  The user moves the finished ISO to PROD
`dvd_store/legacy/` manually.

**Per-disc subfolder:** `<rescue_dir>/<disc_id>-<safe_fingerprint>/` where
`safe_fingerprint` encodes the disc's `disc_fingerprint` for filesystem use (see §2.7).

**Finished ISO name:** `<Title> [<Year>] (<safe_fingerprint>).iso`

- `Title` and `Year` come from the My Movies catalog match (if one exists); otherwise
  `Title = disc.temp_name` and `Year` is omitted.
- `safe_fingerprint` is computed as described in §2.7.
- Example: `Monsters vs. Aliens [2009] (ifo-8c690a14d030a797).iso`

The page shows the full absolute path to the ISO after each action completes.

### 2.7 Fingerprint encoding for filenames

The canonical disc fingerprint format is `ifo:<16-char-hex>`, e.g.
`ifo:8c690a14d030a797` (produced by `compute_dvd_id` in `disc_id.py`).  The `:` is
not safe in filenames on all systems.

**Encoding rule:** replace every `:` with `-`.  Since neither the prefix (`ifo`) nor
the hex digest (`[0-9a-f]{16}`) ever contains `-`, this is fully reversible.

| Canonical | Filename-safe |
|---|---|
| `ifo:8c690a14d030a797` | `ifo-8c690a14d030a797` |

**Reverse rule (import side):** replace every `-` in the parenthesised token with `:`.

**Detection regex** (applied to the filename before `.iso`):
`\(([a-zA-Z0-9-]{6,})\)$` — matches the token in parentheses at the end of the stem.

### 2.8 Cleanup

Rescue work folders, raw images, and mapfiles are **kept indefinitely** until the user
clears them.  The UI shows a "Clear rescue files" button per disc that removes the
entire per-disc subfolder.  There is no automatic expiry.

The rescue work folder is entirely separate from the normal datastore layout
(`dvd_store/`, `cd_store/`, `scratch/`) and must not be touched by any other service
or script.

### 2.9 Rescue API access control

All `/api/rescue/*` endpoints return HTTP 403 when `cfg["environment"] != "dev"`.
This applies even if a client somehow bypasses the hidden tab.

Migration `0046_rescue_runs` creates the empty `rescue_runs` table in **all environments** (including prod) so schema migrations stay synchronised.  The table remains empty in prod under normal operation.

### 2.10 Logging (DEV)

All rescue actions write events to `rip_log_events` in DEV, using the existing schema
(`disc_id`, `drive_label`, `working_title`, `event_type`, `outcome`, `elapsed_seconds`,
`detail`).

New `event_type` values:

| event_type | When written | `outcome` | `detail` |
|---|---|---|---|
| `rescue_started` | Action begins | method: `"makemkv_direct"` / `"ddrescue"` / `"makemkv_from_image"` | — |
| `rescue_completed` | All steps exit 0 | same | **absolute** path to the finished ISO |
| `rescue_cancelled` | User cancels | same | elapsed seconds at cancel |
| `rescue_failed` | Any step exits non-zero | same | last line of stderr (≤ 300 chars) |

---

## 3. PROD — Minimal Changes

### 3.1 Fingerprint-aware legacy import

The existing bulk import path (`scripts/bulk_import.py`) is extended with optional
fingerprint matching.  All existing behaviour for files **without** a fingerprint token
in the filename is unchanged.  No new UI action is added.

**Detection:** a filename matches the rescue naming convention if it contains the token
described in §2.7 immediately before `.iso`.  For example:

```
Monsters vs. Aliens [2009] (ifo-8c690a14d030a797).iso
```

**Fingerprint verification:** compute the ISO's own fingerprint with `compute_dvd_id`.
If it differs from the fingerprint decoded from the filename, **refuse the import** and
write a log entry:

```
Skipped <filename>: filename fingerprint ifo:8c690a14d030a797 does not match
computed fingerprint ifo:b8e9f001b2c3d4e5 — file may be corrupted or mislabelled.
```

**Disc matching:** if fingerprints agree, search PROD `discs` for an existing row with
`disc_fingerprint = <computed_fingerprint>`.

| Existing disc status / quality | Action |
|---|---|
| `status = cancelled` (Not ripped) | Import into this disc record (see §3.2) |
| `status = queued` and `rip_quality IS NULL` (Unripped — never attempted) | Import into this disc record (see §3.2) |
| `status = error` (Failed) | Import into this disc record (see §3.2) |
| `status = ripped` and `rip_quality = "dirty"` (Dirty) | Import into this disc record, with ISO replacement (see §3.3) |
| Any other status (`ripped/clean`, `protected`, `done`, `encoding`, `identifying`, `ripped/rescue`) | Skip: "Disc #N already has status <X>/<quality> — rescue import skipped" |
| No matching disc found | Skip: "No disc with fingerprint <fp> found in PROD — rescue import skipped" |

A file without a fingerprint token behaves exactly as today (new `Disc` row,
`imported = true`, no fingerprint matching).

### 3.2 Importing into an existing disc record

For all matched disc statuses except Dirty (which also requires replacement — see §3.3):

1. Copy the ISO file to `dvd_store/raw/<disc_id>/` (same layout as a normal rip).
2. Update the existing `Disc` row:
   - `raw_path` = new ISO path (relative to datastore root)
   - `rip_quality` = `"rescue"`
   - `imported` = `true`
   - `imported_filename` = original filename
   - `status` = `ripped`
   - `error_message` = `NULL`
   - `rip_method` = `NULL`
   - `needs_rerip` = `false`
3. Write a `rescue_imported` event to `rip_log_events` (see §3.5).
4. Queue encode jobs via `create_encode_jobs`, **respecting the `name_confirmed` gate**
   (same behaviour as a normal rip completion).

Do **not** create a new `Disc` row.  Do **not** clear `disc_fingerprint`, `temp_name`,
`catalog_id`, or any identification data already on the row.

### 3.3 Dirty disc ISO replacement

For a matched disc with `rip_quality = "dirty"`:

1. **Copy the new ISO first** (step 1 of §3.2).  If the copy fails, abort — do not
   touch the existing ISO or encodes.
2. Only after the copy succeeds: cancel or invalidate all existing `EncodeJob` rows for
   this disc (same logic as `invalidate_encode_jobs_for_rerip`).
3. Delete the ISO file(s) previously at `disc.raw_path` (the old dirty ISO).
4. Continue with §3.2 steps 2–4.

For Failed, Cancelled, and Unripped discs there is no prior ISO or encode to remove;
steps 2–3 are skipped.

### 3.4 New `"rescue"` rip quality value

Add `"rescue"` as a valid value for `Disc.rip_quality` (a plain `String` column; no
enum migration required).

**Catalogue display (PROD DVD Catalogue):**

- Quality badge: `✦ Rescue` in a distinct colour (suggest amber-orange, visually
  similar to the Dirty badge but clearly different).  The `✦` symbol is distinct from
  `◇` used by Legacy.
- **Priority:** a rescued disc with `imported = true` renders `✦ Rescue`, not
  `◇ Legacy`.  The `"rescue"` quality check must come **before** the `imported` check
  in the badge rendering logic.
- Filter: a new "Rescue" button in the Quality filter row, alongside Clean / Dirty /
  Failed / Legacy.

**Re-insertion behaviour:** a disc with `rip_quality = "rescue"` is treated the same as
`"clean"` on re-insertion — `would_rerip = False`, no automatic re-rip.  The normal
pipeline does not touch a rescued disc unless the user explicitly queues a manual retry.

### 3.5 PROD import logging

When a rescue import completes successfully, write a `rescue_imported` event to
`rip_log_events` on the matched disc:

| Field | Value |
|---|---|
| `event_type` | `"rescue_imported"` |
| `disc_id` | matched disc's id |
| `outcome` | `"rescue"` |
| `detail` | `"filename=<filename>; fingerprint=<fp>; previous status=<X>, quality=<Y>"` |

### 3.6 Regression tests to add

| Test | Suite | What it asserts |
|---|---|---|
| `test_rescue_import_into_failed_disc` | DVD | Matching fingerprint, `status=error` → disc becomes `ripped/rescue`, `imported=true`, ISO path set, `rescue_imported` event written |
| `test_rescue_import_into_cancelled_disc` | DVD | `status=cancelled` → same result |
| `test_rescue_import_into_unripped_disc` | DVD | `status=queued`, `rip_quality=NULL` → same result |
| `test_rescue_import_into_dirty_disc_replaces_iso` | DVD | `rip_quality=dirty` → new ISO copied first; then old encodes invalidated, old ISO removed; encodes re-queued |
| `test_rescue_import_dirty_copy_failure_leaves_disc_unchanged` | DVD | Copy step fails → old ISO and encodes untouched, disc still dirty |
| `test_rescue_import_fingerprint_mismatch_refused` | DVD | Filename fingerprint ≠ computed fingerprint → import refused, logged, no disc row changed |
| `test_rescue_import_no_matching_disc_skipped` | DVD | Fingerprint not in DB → skipped with log |
| `test_rescue_import_clean_disc_skipped` | DVD | `rip_quality=clean` → skipped with log |
| `test_rescue_quality_no_rerip_on_reinsertion` | DVD | `rip_quality=rescue` → `would_rerip=False` on `_find_existing_disc` |
| `test_rescue_no_fingerprint_behaves_as_before` | DVD | Filename without fingerprint token → existing import path unchanged |
| `test_rescue_badge_takes_precedence_over_legacy` | UI | A disc with `imported=true` and `rip_quality="rescue"` renders `✦ Rescue` badge, not `◇ Legacy` |

---

## 4. Out of Scope (noted for future reference)

- A `"unrecoverable"` disc status for discs that failed rescue and should not be
  retried.  Would require a new `DiscStatus` enum value and catalogue treatment.
- Manually reverting a rescued disc back to `error` status after reviewing the ISO.
- Automated cross-environment transfer (copying the ISO from DEV to PROD directly).
- Rescue of CDs — ddrescue and MakeMKV are DVD/Blu-ray tools; imperfect CD tracks are
  handled by cdparanoia re-rip.
- Blu-ray support (future; would use `makemkvcon` with a Blu-ray device).
