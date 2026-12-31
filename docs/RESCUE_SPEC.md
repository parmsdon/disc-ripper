# Rescue Tab — Specification

> Status: **Draft** — partial implementation in progress.  
> Scope: Both prod and dev; each environment uses its own drives, database, and rescue_dir.

---

## 1. Overview

The Rescue tab provides a last-resort recovery path for discs that the normal ripping
pipeline could not read cleanly. It is available in both prod and dev; each environment
operates entirely independently (no cross-environment copying, no shared state). The
normal DVD and CD pipelines are unchanged.

---

## 2. Environment and Drive Selection

### 2.1 Active drives and disc selection

The Rescue tab operates on the disc currently in a drive for the current environment.
It is enabled only when **all three** conditions hold:

| Condition | Detail |
|-----------|--------|
| Ripping is stopped | `ripping_enabled = false` in the `settings` table |
| Exactly one active drive has a disc | Among all active drives with `env = <current_env>`, exactly one has a Disc row associated with it |
| That disc is rescue-eligible | The disc's status/quality is Failed, Not ripped (cancelled), Dirty, or Rescued |

**Drive resolution:** determined from the `drives` table (not the config file), so the
API machine (which may run with `drives: []`) resolves the same row seeded by the ripper.

### 2.2 Rescue-eligible disc criteria

| Status / Quality | UI label | Eligible? |
|---|---|---|
| `status=error` | Failed | Yes |
| `status=cancelled` | Not ripped | Yes |
| `status=ripped`, `rip_quality=dirty` | Dirty | Yes |
| `status=ripped`, `rip_quality=rescued` | Rescued | Yes — can be improved |
| Any clean / done state | — | No |

A disc with `rip_quality = "rescued"` stays eligible so it can be improved in a later
session.

### 2.3 Tab enable / disable

**Disabled state:** the tab link is replaced by a greyed-out, unclickable element with
a hover tooltip showing the first failing check in this order:

0. `rescue_dir` not configured: `"storage.rescue_dir not configured on ripper — set it in <env>.yaml on rimmer"`
1. Ripping running: `"Stop ripping first to start a rescue session."`
2. Multiple drives have discs: `"Multiple drives have discs — eject all but one."`
3. No disc in any drive: `"No disc in any drive."`
4. Disc not yet fingerprinted: `"Disc not yet fingerprinted — wait for the next poll."`
5. Disc not eligible: `"Disc in drive is already clean — no rescue needed."`

**Exception:** while any `rescue_run` row for the current env has
`status IN ("pending", "running")`, the tab stays enabled so the user can always watch
progress and cancel.

If the user is already on the Rescue tab when it becomes disabled (and no run is active),
the UI navigates them to Drive Status.

The tab re-evaluates every 2 s.

#### Collision guard

While any active rescue run exists (status pending/running):
- `PUT /api/settings/ripping-enabled` with `ripping_enabled: true` → HTTP 409.
- `start_eligible_rip_jobs` skips queued rip jobs for drives in the same environment.

---

## 3. Rescue Work Folder Layout

**`rescue_dir`** is set in `config/<env>.yaml` on the ripper machine
(`storage.rescue_dir`). Recommended values:

```
dev:  /projects/dvd_rescue/dev
prod: /projects/dvd_rescue/prd
```

The ripper reports its configured rescue_dir (and whether it exists) via the
`ripper_rescue_dir` DB Setting, updated each poll. The API reads this Setting; it does
not inspect its own config for rescue_dir. Free space is reported via
`ripper_rescue_free_gb`.

**Per-disc subfolder:** `<rescue_dir>/<disc_id>-<safe_fingerprint>/`  
`safe_fingerprint` replaces every `:` with `-`
(e.g. `ifo:8c690a14d030a797` → `ifo-8c690a14d030a797`).

**Files within the per-disc subfolder:**

| File | Description |
|------|-------------|
| `disc.img` | ddrescue raw image (keyed by disc, not drive) |
| `disc.map` | ddrescue mapfile (always preserved; enables drive-to-drive resumption) |
| `run_<id>.log` | Per-run stdout+stderr |
| `<Title> [<Year>] (<safe_fp>).iso` | Final decrypted ISO after Make ISO & replace |
| `dvdbackup_tmp_<run_id>/` | Temporary VIDEO_TS tree; only present in Make ISO fallback path; removed on success |

**Stored paths:** `rescue_runs.iso_path` stores the path **relative to `rescue_dir`**.
Moving rescue storage to a new disk is then a config change plus moving the folder. The
API assembles the display path as `<rescue_dir>/<relative_path>`.

**Existing files:** disc 2197's image and mapfile at `/projects/dvd_rescue/`
must be moved into the new per-env layout
(`/projects/dvd_rescue/dev/2197-<safe_fp>/`) rather than deleted. This is a
one-time manual step listed in the implementation plan.

---

## 4. ddrescue Action

### 4.1 CSS unlock

Before the ddrescue passes, run a quick `makemkvcon --scan disc:N` where `N` is the
MakeMKV device index for the drive (resolved via `find_disc_index`, same as the existing
rip path). This authenticates the drive for CSS-protected discs, allowing ddrescue to
read the scrambled sectors. Scan output is streamed to the log pane. If the scan exits
non-zero, log a warning but continue to the ddrescue passes (some discs are not
CSS-protected).

### 4.2 ddrescue passes

A single **ddrescue** button runs two passes back-to-back against the same mapfile,
with no timeout:

**Pass 1** (fast, no-scrape):
```
ddrescue -b 2048 -n --mapfile-interval=10 <device> disc.img disc.map
```

**Pass 2** (scrape; flags depend on whether this drive has previously run on this disc):

*New drive* (no prior ddrescue run on this drive for this disc):
```
ddrescue -b 2048 -d -r0 -M --mapfile-interval=10 <device> disc.img disc.map
```

*Same/known drive* (this drive already contributed to the mapfile):
```
ddrescue -b 2048 -d -r0 --mapfile-interval=10 <device> disc.img disc.map
```

`-M` (`--retrim`) re-marks every sector the previous drive reported as confirmed-bad
(`-` status) as non-scraped (`/`), so the new drive re-attempts every area the first
drive could not read.  Without it, ddrescue skips `-` sectors entirely and a fresh drive
finishes in seconds having read nothing new.  `-M` is only applied when a mapfile already
exists (prior-run data to re-examine); if no mapfile exists yet it is omitted.

`-b 2048` is required for optical media (avoids "Unaligned read error" with direct I/O).  
`--mapfile-interval=10` keeps the mapfile fresh for the progress panel (§7) without
significant performance impact.

The mapfile is **always preserved** on completion, failure, or cancel. Re-clicking
the button resumes from where the previous run left off (ddrescue reads the existing
mapfile automatically).

Non-zero exit code from either pass: log `ERROR: ddrescue pass N failed (rc=X)` and set
`rescue_run.status = "failed"`.

`ddrescuelog -t` summary is logged after each pass (falls back gracefully if not
installed).

### 4.3 Unreadable bytes

After both passes complete (or on failure/cancel with a mapfile present), parse the
mapfile and write `rescue_run.ddrescue_unreadable_bytes` = total bytes in sectors whose
status is not `+` (rescued). This is the per-run figure used in the drive history pills
and quality comparison.

**Methodology note (shown as a tooltip in the tab):**
> ddrescue counts any unreadable sector on the disc, including areas outside video files.
> dvdbackup counts only zero-filled blocks within files it copied. The comparison is
> slightly conservative against ddrescue.

### 4.4 Cancel

The Cancel button sends SIGTERM (5 s grace, then SIGKILL) to the current ddrescue
process. The mapfile and partial image are preserved. The run is marked `cancelled`.

---

## 5. Per-Disc Drive History

The image and mapfile are **keyed by disc** (not by drive). Running ddrescue on the same
disc in a different drive resumes from the existing mapfile, filling in sectors the
previous drive could not read.

Every ddrescue run is kept in `rescue_runs` permanently, even after files are cleared.
Each row captures `drive_label`, `created_at`, and `ddrescue_unreadable_bytes`.

**Display:** one pill per drive this disc has been ddrescue'd in, using the unreadable
bytes from that drive's **most recent** run, in chronological order (oldest first):

```
[ Drive 1 · 7 Dec · 1.25 MB bad ]   [ Drive 2 · 8 Dec · 0.80 MB bad ]
```

- The drive the disc is **currently in** is highlighted.
- Active drives in this environment that have not yet attempted this disc are shown as
  dim pills: `[ Drive 2 · untried ]`.
- If a run is in progress, the current drive's pill shows a live counter from the
  progress panel (§7) instead of a fixed byte count.

---

## 6. Quality Comparison

Once `disc.img` exists (i.e. any ddrescue run for this disc has produced an image,
even partial), the status panel shows a quality comparison:

| Source | Figure |
|--------|--------|
| Rescue | `ddrescue_unreadable_bytes` from the most recent completed ddrescue run |
| Existing rip | `unreadable_bytes` from the most recent completed rip job |

Display example:
```
Rescue:    0.80 MB bad
Existing:  2.14 MB lost (dvdbackup)   → Already better ✓
```

If `rip_job.unreadable_bytes` is NULL: `"Existing: unknown (⚠ comparison unavailable)"`.

---

## 7. Progress Panel

The progress panel sits **above** the raw output pane (which is collapsible; collapsed
by default when no run is active). It is shown whenever a ddrescue run exists for the
current disc (running, done, failed, or cancelled).

The panel reads from the **mapfile**, not from ddrescue's screen output. The
rescue_worker parses the mapfile periodically (whenever it changes, via `inotify` or a
short poll) and writes the results to `rescue_run` columns in the DB:

| Column | Type | Description |
|--------|------|-------------|
| `mapfile_total_bytes` | BigInteger | Total disc size from the mapfile |
| `mapfile_rescued_bytes` | BigInteger | Bytes in `+` (rescued) status |
| `mapfile_bad_bytes` | BigInteger | Bytes confirmed unreadable |
| `mapfile_phase` | VARCHAR(20) | `copying` / `trimming` / `scraping` / `retrying` / `done` |
| `mapfile_updated_at` | DateTime | When the mapfile was last parsed by the worker |

**Frontend-computed from successive polls:**
- Read rate: Δ`mapfile_rescued_bytes` / Δtime
- Time since rescued bytes last increased: compare successive `mapfile_rescued_bytes`

**Progress panel content:**

1. **Phase:** e.g. `"Copying (pass 1 of 2)"` / `"Scraping (pass 2 of 2)"`.

2. **Progress bar + summary:**  
   Bar sections: rescued (green) / confirmed bad (red) / untried (grey).  
   Text: `"84.3% rescued · 0.80 MB bad · 1.2 GB still to try"`

3. **Live comparison:**
   `"Rescue: 0.80 MB bad  ·  Existing: 2.14 MB lost  →  Already better ✓"`  
   (or `"No usable rip"` / `"Unknown"` when no comparison is available.)

4. **Timing:** `"Elapsed: 23 min  ·  Rate: 4.2 MB/s  ·  Last progress: 2 min ago"`
   - "Last progress" turns amber after 5 minutes, red after 15 minutes.
   - Red: show hint `"This drive can't read the remaining area — consider Cancel and trying another drive."` No automatic timeout is applied.

5. **Disc map:** Thin horizontal bar across the full disc width, coloured by sector
   status: green = rescued, red = confirmed bad, grey = untried.

6. **Make ISO & replace** button (see §8), shown whenever `disc.img` exists regardless
   of whether a run is currently active.

---

## 8. Make ISO & Replace

A **manual button** enabled only when `disc.img` exists **and** one of:
- The disc has no usable rip (Failed, Not ripped, Cancelled), OR
- `ddrescue_unreadable_bytes` < `rip_job.unreadable_bytes` for the most recent runs, OR
- `rip_job.unreadable_bytes` is NULL (shows inline warning: `"Existing rip quality unknown — replace at your own risk"`)

Otherwise greyed with a hover reason, e.g.:
`"Rescue (1.2 MB bad) is worse than existing rip (0.4 MB lost) — cannot replace."`

This action runs as a `make_iso_and_replace` rescue run on the ripper.

### 8.1 Steps

1. **Decrypt & build ISO (Step 1/5) — primary path (libdvdcss):**  
   Call `common.dvd_decrypt.decrypt_dvd_image(disc.img, dest_iso)` where `dest_iso`
   is the final path on the datastore. The function writes to `dest_iso.tmp` then renames
   atomically on success; no extra copy to the rescue disk is made.  
   Progress lines are streamed into the console panel via log callback + periodic DB refresh.

   **Fallback** (if libdvdcss decrypt fails):
   a. `dvdbackup -M -p -i disc.img -o dvdbackup_tmp_<run_id>/ -n <disc_label>`  
      Reads the ddrescue image with libdvdcss, writes decrypted `VIDEO_TS/` tree.
   b. `mkisofs -dvd-video -V <vol_label> -o <iso_path> dvdbackup_tmp_<run_id>/<disc_label>/`  
      Packs VIDEO_TS into a DVD-Video ISO. `output_bytes` tracks ISO growth.
   c. If dvdbackup or mkisofs fails, the job fails with both error logs — there is no
      further fallback. `makemkvcon backup` accepts only physical disc sources (`disc:N`)
      and cannot be used with an image file.
   d. Remove `dvdbackup_tmp_<run_id>/` on success.

   At the **start** of step 1 any stale `dvdbackup_tmp_*/` folders, `makemkv_tmp_*.iso`
   files, and partial ISOs from prior failed attempts are removed.

2. **Quality check (Step 2/5):**  
   Parse mapfile → `ddrescue_unreadable_bytes`. `rip_quality` = `"clean"` if 0,
   else `"rescued"`.

3. **Install ISO on datastore (Step 3/5):**
   - **Primary path**: ISO is already at `dest_iso` (decrypt wrote it there); clean up old
     ISOs in the same directory. No copy needed.
   - **Fallback path**: Copy the new ISO from the rescue disk to `dvd_store/raw/<disc_id>/`
     on the datastore. Copy first; only after success proceed to step b.
   b. Invalidate/delete all existing EncodeJob rows for this disc (same as
      `invalidate_encode_jobs_for_rerip`).
   c. Delete the old ISO at `disc.raw_path` (if any).
   d. Update `Disc`:
      - `raw_path` = new ISO path
      - `rip_quality` = `"clean"` if `ddrescue_unreadable_bytes == 0`, else `"rescued"`
      - `rip_method` = `"ddrescue"`
      - `status` = `ripped`
      - `error_message` = NULL
      - `needs_rerip` = false
   e. Queue encode jobs (respecting `name_confirmed` gate).

4. **Encodes & log event (Step 4/5):**  
   Write `rescue_imported` event to `rip_log_events` (see §8.2).

5. **Cleanup (Step 5/5):**
   - `rip_quality = "clean"` → delete `disc.img` and `disc.map` (fully recovered);
     stamp `cleared_at` on all prior rescue runs for this disc.
   - `rip_quality = "rescued"` → **keep** `disc.img` and `disc.map` so a later drive
     can build on them.

**Progress display during Make ISO & replace:** pills tick only when each step writes
its `Step N/5: Done.` marker — so a failed run never shows a completed step as ✓:  
`✓ Decrypt & build ISO · ✓ Quality check · ✓ Install on datastore · ✓ Encode jobs queued`

If the ISO install fails at step 3: abort — do not touch the existing ISO or encodes.

### 8.2 `rescue_imported` log event

| Field | Value |
|---|---|
| `event_type` | `"rescue_imported"` |
| `disc_id` | matched disc's id |
| `outcome` | `"rescue"` |
| `detail` | `"rescue_bad=N; existing_lost=M (or unknown); previous status=X, quality=Y"` |

---

## 9. Quality Values

| Scenario | `rip_quality` | `rip_method` | Catalogue pill |
|----------|--------------|--------------|---------------|
| Make ISO & replace → 0 unreadable bytes | `"clean"` | `"ddrescue"` | `✓ Clean · ddrescue` |
| Make ISO & replace → >0 unreadable bytes | `"rescued"` | `"ddrescue"` | `✦ Rescued` (amber) |

**`"rescued"` quality:**
- **Not** a re-rip trigger: treated the same as `"clean"` on re-insertion
  (`would_rerip = False`).
- **Still eligible** for the Rescue tab (see §2.2) so it can be improved later.
- Catalogue pill: `✦ Rescued` in amber, distinct from `⚠ Dirty` (orange-red) and
  `◇ Legacy` (grey).
- **Badge priority:** the `"rescued"` check comes before the `imported` check in the
  badge rendering logic, so a rescued-imported disc shows `✦ Rescued`, not `◇ Legacy`.
- **Quality filter:** a new `Rescued` button in the catalogue quality filter row.

---

## 10. Lost Bytes for Pipeline Rips

### 10.1 dvdbackup rips (`rip_method = "dvdbackup"`)

At job completion in `job_starter.py`, parse all `padding N blocks` lines from the
dvdbackup log. Sum N × 2048 bytes = `rip_job.unreadable_bytes`. If no such lines appear,
`unreadable_bytes = 0`.

### 10.2 MakeMKV rips (`rip_method = "makemkv"`)

Examine MakeMKV log for failed-read messages. If a reliable byte count can be extracted,
write it; otherwise leave `unreadable_bytes = NULL`. NULL means unknown, not zero.

### 10.3 Backfill script

`scripts/backfill_unreadable_bytes.py` (not a migration):
- Reads all `rip_job` rows with `unreadable_bytes IS NULL` and an existing stored log.
- Parses `padding N blocks` from stored logs.
- `--dry-run`: prints disc id, job id, computed bytes; no writes.
- `--apply`: updates the rows.
- Run separately on dev and prod.

### 10.4 Catalogue display

When `rip_job.unreadable_bytes` is known, the catalogue Dirty pill becomes:

```
⚠ Dirty · dvdbackup · 2.14 MB lost
```

Title attribute (tooltip) shows exact bytes. When unknown: `⚠ Dirty · dvdbackup`
(no `· N MB lost`).

The catalogue API returns `disc_unreadable_bytes` (from the most recent completed rip
job) alongside existing fields.

---

## 11. Output Pane

**Terminal semantics** when building the DB log tail (applied by the ripper before
storing in `rescue_runs.log`):
- `\r` (carriage return): return to start of current line (overwrite in-place).
- `ESC[nA` (cursor-up n lines): move up n lines (overwriting previous content).
- Other ANSI escape codes: stripped.

This prevents ddrescue's status block from flooding the pane as thousands of intermediate
lines.

**Incremental fetch** (`GET /api/rescue/log?run_id=N&offset=M`):
- Response includes `total_bytes` (total bytes written to the DB log since run start)
  and `reset` (boolean). If `reset = true`, the UI clears accumulated text and restarts
  at offset 0. This handles the case where the stored tail was trimmed between polls.

**Style:** 14 px monospace, line-height 1.4, `#f5d76e` text on `#0a0a0a` background.

The pane is **collapsible** (collapsed by default when no run is active).

---

## 12. API Changes

### 12.1 Remove 403 guard

Remove `_require_dev()` / HTTP 403 guard from all `/api/rescue/*` endpoints.

### 12.2 `/api/rescue/status` additions

Additional fields in the response:

```json
{
  "drive_history": [
    {
      "drive_label": "Drive 1",
      "run_date": "2026-12-07",
      "unreadable_bytes": 1310720,
      "is_current_drive": true
    }
  ],
  "untried_drives": ["Drive 2"],
  "existing_rip_unreadable_bytes": 2244608,
  "existing_rip_method": "dvdbackup",
  "rescue_dir_free_gb": 42.1,
  "current_run": {
    "mapfile_total_bytes": 7340032000,
    "mapfile_rescued_bytes": 7338721280,
    "mapfile_bad_bytes": 1310720,
    "mapfile_phase": "scraping",
    "mapfile_updated_at": "2026-12-07T14:23:00",
    "ddrescue_unreadable_bytes": null
  }
}
```

### 12.3 `/api/rescue/start` changes

- Remove `makemkv_direct` and `makemkv_from_image` from valid actions.
- Add `make_iso_and_replace` as a valid action.
- Drive query uses current env (`cfg["environment"]`) instead of hardcoded `"dev"`.
- `RescueRun.env` set from `cfg["environment"]`.

### 12.4 Enable condition change

Replace the existing check (`last completed rip job outcome in ("failed", "dirty")`)
with the broader eligibility criteria in §2.2 (Failed / Not ripped / Dirty / Rescued).

---

## 13. Shared-Code Changes (require approval before implementation)

| Component | Change | Risk |
|-----------|--------|------|
| `common/models.py` | `RipJob.unreadable_bytes` BigInteger nullable | Low — additive |
| `common/models.py` | `RescueRun.ddrescue_unreadable_bytes` BigInteger nullable | Low — additive |
| `common/models.py` | `RescueRun.mapfile_total_bytes`, `mapfile_rescued_bytes`, `mapfile_bad_bytes` BigInteger nullable (×3) | Low — additive |
| `common/models.py` | `RescueRun.mapfile_phase` VARCHAR(20) nullable | Low — additive |
| `common/models.py` | `RescueRun.mapfile_updated_at` DateTime nullable | Low — additive |
| `common/models.py` | `Disc.rip_quality = "rescued"` | Low — string value, no enum migration |
| Alembic migration (new) | Add all columns above | Low |
| `ripper_service/job_starter.py` | Parse `padding N blocks` → `rip_job.unreadable_bytes` at job completion | Medium — approved in principle; shared completion path |
| `api/routes/catalog.py` | Add `disc_unreadable_bytes` to catalogue response | Low — additive |
| `api/routes/catalog.py` | Add `"rescued"` quality filter | Low — additive |
| `api/routes/discs.py` | Remove fingerprint-in-filename Legacy import rule entirely | Medium — removes existing behaviour |

---

## 14. Regression Tests

New scenarios to add (all `test_dvd_regression.py` unless noted):

| # | Test | What it asserts |
|---|------|-----------------|
| 52 | `test_rescue_tab_enabled_in_prod` | Rescue status endpoint returns 200 (not 403) in prod env |
| 53 | `test_rescue_enabled_one_drive_dirty` | Exactly one active drive with dirty disc → tab enabled |
| 54 | `test_rescue_disabled_multiple_drives_with_discs` | Two active drives with discs → tab disabled, reason includes "multiple" |
| 55 | `test_rescue_eligible_rescued_disc` | Disc with `rip_quality=rescued` is eligible |
| 56 | `test_rescue_ddrescue_includes_css_unlock_scan` | ddrescue action runs `makemkvcon --scan` before passes |
| 57 | `test_rescue_drive_history_pills` | ddrescue runs on two drives → two drive history entries in status response |
| 58 | `test_rescue_quality_comparison_better` | `ddrescue_unreadable_bytes` < `rip_job.unreadable_bytes` → `already_better=True` in response |
| 59 | `test_rescue_quality_comparison_unknown` | `rip_job.unreadable_bytes IS NULL` → `existing_rip_unreadable_bytes=None` |
| 60 | `test_rescue_make_iso_replace_cleans_disc` | 0 unreadable bytes → `rip_quality=clean`, img+map deleted |
| 61 | `test_rescue_make_iso_replace_rescued_disc` | >0 unreadable bytes → `rip_quality=rescued`, img+map kept |
| 62 | `test_rescue_make_iso_replace_fp_mismatch_stops` | Fingerprint mismatch → `fingerprint_mismatch=True`, disc unchanged |
| 63 | `test_rescue_make_iso_replace_copy_fail_leaves_disc` | Copy fails at step 3a → disc unchanged, old ISO intact |
| 64 | `test_rescue_make_iso_replace_disabled_when_worse` | rescue worse than existing rip → endpoint returns 409 or 400 |
| 65 | `test_rescue_unreadable_bytes_dvdbackup_parsing` | Log with `padding 512 blocks` → `unreadable_bytes = 1048576` |
| 66 | `test_rescue_mapfile_progress_written_to_db` | Worker parses mapfile → `mapfile_*` columns updated on run row |
| 67 | `test_rescue_disc_img_relative_path` | `iso_path` stored relative to `rescue_dir` |
| 68 | `test_rescue_quality_no_rerip_rescued_disc` | `rip_quality=rescued` → `would_rerip=False` on re-insertion |
| 69 | `test_rescue_catalogue_dirty_pill_shows_mb_lost` (UI) | Dirty disc with known `unreadable_bytes` → pill shows `N MB lost` |
| 70 | `test_rescue_catalogue_rescued_filter` (UI) | Rescued quality filter includes rescued disc |
| 71 | `test_rescue_badge_rescued_before_legacy` (UI) | `imported=True` + `rip_quality=rescued` → `✦ Rescued`, not `◇ Legacy` |

Delete: `test_rescue_endpoints_return_403_in_prod`

---

## 15. Phase Label

The progress panel derives a human-readable phase label from the mapfile status line character
(`mapfile_status_char`), parsed from the first non-comment line of the ddrescue mapfile.
The pass number (`mapfile_phase`) comes from the third field of that same line.

| Char | Label | When it appears |
|------|-------|-----------------|
| `?` | Copying | Initial fast copy (pass 1, `-n`) reading non-tried sectors |
| `*` | Trimming | Refining bad-sector boundaries (trimming phase) |
| `/` | Scraping | Direct-I/O scrape of non-scraped sectors (pass 2, `-d`) |
| `-` | Retrying | Bad-sector retry phases within a pass |
| `+` | Finished | All sectors in this pass are resolved |

Unknown characters are stored and displayed as "Pass N" (no suffix) rather than dropping the phase entirely.

---

## 16. Keep-Best for Rescue

When comparing a new pipeline rip against a rescue ISO, the comparison uses the
`ddrescue_unreadable_bytes` from the ddrescue run that actually produced the installed
ISO (via `make_iso_and_replace`), not the most-recent ddrescue run.  This prevents a
later ddrescue attempt that produced a lower unreadable figure (but was never installed)
from blocking a pipeline rip that is actually better than the installed rescue ISO.

The `disc.raw_path` is used to identify the installed ISO; the rescue run whose
`ddrescue_unreadable_bytes` is used is the one whose `iso_path` matches `raw_path`.

---

## 17. Out of Scope

- Rescue of CDs — cdparanoia re-rip handles imperfect CD tracks.
- Blu-ray support.
- Automated cross-environment transfer.
- `"unrecoverable"` disc status.
- Reverting a rescued disc back to error status.
