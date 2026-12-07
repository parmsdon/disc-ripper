# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Always commit and push at the end of every task, and report the commit hash. A change is not done until it is on origin/main.

After adding a migration, apply it on dev (`alembic upgrade head`) before testing, and say so in your report.

## Database safety

**Never terminate connections or run hand-written DDL/DML against `discripper_dev` or `discripper` (prod).** This means:
- Do not call `pg_terminate_backend` or any other administrative command that kills connections on those databases.
- Do not run `ALTER TABLE`, `CREATE TABLE`, `DROP TABLE`, `UPDATE`, `DELETE`, or any other DDL/DML directly against `discripper_dev` or `discripper`. All schema changes go through Alembic; all data fixes use a one-off script shown to the user first.
- If a migration is blocked (e.g. by a lock-holding connection), **stop and report it to the user** — do not try to clear the blocker yourself.
- Do not try alternative authentication methods (`peer`, `ident`, password variations) after a connection is refused. Report the refusal and stop.

## DVD pipeline protection

**DVD pipeline is the reference implementation** (`docs/RIP_WORKFLOW_SPEC.md`). CD work must use CD-specific code paths. Any change to shared code (`job_starter`, `job_rollback`, `main.py` detection, `encode_queue`, `discs`/`drives` API, `DriveStatus`/`DataEditing` shared components, `disc_status_text`, `models`) must be listed in the plan and approved before it is made. Run **all three** regression suites (DVD + CD + UI) before every commit and report the result with the commit hash.

```bash
scripts/run_regression.sh
```

A git pre-push hook (`scripts/hooks/pre-push`) enforces this automatically — it runs all three suites and blocks the push if any fail. **Do not bypass the hook with `--no-verify`** unless the user explicitly authorises it for a genuine emergency. Install the hook with:

```bash
scripts/install_hooks.sh
```

Tests run against the dedicated `discripper_test` database — **never** `discripper_dev` or `discripper_prod`. `tests/conftest.py` creates and migrates that database automatically on first run; no manual setup is needed. Do not set `DISCRIPPER_ENV=dev` when running the regression suites.

UI tests use behavioural/content assertions (no pixel baselines). The Discord board text snapshot lives in `tests/ui_snapshots/discord_board.txt`; first run creates it, second run compares. If the snapshot needs updating (e.g. fixture data changed), delete the file, rerun, and commit the new snapshot — this must be listed in the plan.

## Library folder rule

**Never remove or recreate `library/` or its section subfolders** (`dvd/iso`, `dvd/plex`, `dvd/iphone`, `cd/flac`, `cd/mp3`, or any other section mounted by a container). The Samba and Plex containers on holly bind-mount these directories; deleting and recreating a mount point leaves the container attached to the old inode, breaking its view of the share.

- To reset library contents: empty the **contents** of each section folder (remove files and per-title/artist/album subfolders inside it), but leave the folder itself in place.
- This applies to `scripts/reset_dev_data.py`, `common/library_gen.py` (stale-link cleanup), and any other script or deploy step that touches `library/`.

## Commands

### Flask API
```bash
export DISCRIPPER_ENV=dev
python3 api/app.py
# Listens on 0.0.0.0:5000; check http://localhost:5000/api/ping
```

### React frontend (separate terminal)
```bash
cd frontend
npm install   # first time only
npm run dev   # dev server on port 5173, proxies /api to localhost:5000
```

### Database migrations
```bash
export DISCRIPPER_ENV=dev
alembic upgrade head          # apply all pending migrations
alembic downgrade -1          # roll back one migration
alembic revision --autogenerate -m "description"   # generate new migration
```

**Revision ID length**: `alembic_version.version_num` is `varchar(32)`. New revision IDs must be **32 characters or fewer** — Alembic uses the `revision:` string as the stored value. The convention `NNNN_short_description` is fine as long as the total stays within that limit.

**No data fixes for specific record IDs in migrations**: disc IDs, job IDs, and other record IDs differ between dev and prod. Never put `WHERE id = <N>` or equivalent in a migration. Use a one-off script or give the user SQL instead.

### Seed reference data
```bash
export DISCRIPPER_ENV=dev
python3 scripts/seed.py
# Idempotent — safe to re-run. Seeds encode_profiles and drives from config.
```

### Generate library (CLI)
```bash
export DISCRIPPER_ENV=prod
python3 scripts/generate_library.py           # wipe and rebuild library
python3 scripts/generate_library.py --dry-run # preview: counts + skipped discs, no files written
```
The UI's "Generate Library" button is disabled while prerequisites are unmet, but the script
bypasses that gate intentionally — it already skips discs whose encodes aren't done.
Re-running always converges: stale links are removed, newly-complete discs are added.

## Services

Do not start long-running services (API, encoder, Vite, ripper) yourself. Ask the user to restart them via the tmux start script. If you must start one for a quick check, stop it before finishing.

## Rip workflow and drive card

Rip workflow and drive card behaviour must match `docs/RIP_WORKFLOW_SPEC.md`. Do not add statuses, pills or buttons not in the spec without asking.

## Architecture

### Two-machine deployment
- **Ripper machine**: runs `ripper_service` (not yet implemented). Optical drives are physically attached here. Drives are configured per-environment in `config/<env>.yaml` (`drives:` list).
- **App/DB machine**: runs Postgres, the Flask API, React frontend, `encoder_service`, and `mymovies_sync`. The `drives:` list in its config should be empty (`drives: []`).
- Shared NFS storage: `/mnt/datastoredev` (dev) and `/mnt/datastore` (prod).
- `dev` and `prod` are fully separate deployments, not just a config flag: separate Postgres DBs, separate NFS mounts, and separate clones of this repo (`/projects/ripperdev` vs `/projects/ripper`). The `Drive.env` column ties each seeded drive row to one environment. See `DEPLOYMENT.md` for machine setup steps.

### Environment / config
- `DISCRIPPER_ENV` env var (`dev` or `prod`) selects `config/<env>.yaml`. Defaults to `dev`.
- Config files are gitignored — copy from `config/<env>.yaml.example`. The loader validates that the `environment:` field inside the YAML matches the requested env, guarding against copy-paste misconfiguration.
- `common/config.py` is the single config loader used by all services. `get_db_url()` and `get_store_path()` build derived values from the loaded config dict.
- `psycopg2` is provided by the system package `python3-psycopg2` (not pip). Venvs must be created with `--system-site-packages` so pip packages can see it. `psycopg2-binary` fails to build on newer Fedora/Python.
- The app/DB machine installs `requirements.txt` (Flask, SQLAlchemy, alembic); the ripper machine installs the lighter `requirements-ripper.txt` (no Flask/Flask-Cors, since it never runs the API).

### Flask API (`api/`)
- `api/app.py` wires up Flask, CORS, a scoped SQLAlchemy session (`DB_SESSION`), and registers blueprints. The session is stored on `current_app.config["DB_SESSION"]` and cleaned up via `teardown_appcontext`.
- Route modules (`api/routes/`) each define a Blueprint. Routes access the DB session with `current_app.config["DB_SESSION"]()`.
- All blueprints are prefixed `/api/<resource>/`.
- No auth — trusted LAN only.

### SQLAlchemy models (`common/models.py`)
- All models in one file. Postgres enums are defined as Python `str` enums and used as SQLAlchemy `Enum` columns.
- **Disc** is the central model: links to `Drive`, `Catalog`, `CDTrack`, `LookupCandidate`, `RipJob`, and `EncodeJob` via relationships.
- `disc_fingerprint`: CDDB/MusicBrainz disc ID for CDs; Volume ID/Volume Set ID for DVDs. Used for dedup and re-rip detection.
- `needs_rerip` on `Disc`: set true if any CD track came back imperfect/failed, so a re-rip can be offered on next disc insertion.
- `Drive.drive_type` is a nullable *capability hint*, not the actual per-disc media type — the real type is detected at rip time via `udevadm info --query=all --name=/dev/srX` (`ID_CDROM_DVD=1` / `ID_CDROM_CD=1`). Leaving it unset makes a drive eligible for both DVD and CD jobs.

### Alembic migrations (`api/migrations/`)
- `alembic.ini` points `script_location = api/migrations`.
- `api/migrations/env.py` loads the DB URL from `common/config.py` at migration time, so `DISCRIPPER_ENV` drives which database is targeted.
- Migrations use `PGEnum(..., create_type=False)` for all enum columns and call `.create(bind, checkfirst=True)` / `.drop(bind, checkfirst=True)` explicitly in `upgrade`/`downgrade`. This is required for Postgres — SQLAlchemy won't auto-create `CREATE TYPE` inside `op.create_table`.

### React frontend (`frontend/`)
- Vite + React 18 + react-router-dom v6. No state management library.
- All API calls go through `frontend/src/api/client.js`. Vite proxies `/api` to `localhost:5000` in dev; in prod the Flask server serves both.
- Tab layout in `App.jsx`; each tab is a page component in `frontend/src/pages/`.
- `package-lock.json` is gitignored — `npm install` regenerates it.

### Services (not yet implemented)
- `ripper_service/`: will poll drives, detect disc insertions, create `RipJob`s and execute `dvdbackup` (DVD → ISO via local scratch, then `mkisofs -dvd-video`) or `cdparanoia` (CD → WAV per track, bit-accurate with error correction), setting per-track `rip_quality`.
- `encoder_service/`: will pick up completed rip jobs and run encode jobs per `EncodeProfile`.
- `mymovies_sync/`: will sync the My Movies SQL Server catalog (ODBC, read-only source of truth for DVDs) into the `catalog` table. One `catalog` entry can map to multiple `Disc`s (re-rips, special editions); that mapping is made by hand in the Data Editing tab.
- Metadata lookups (CDDB/MusicBrainz for CDs) store every candidate match in `lookup_candidates`; the user picks one via the Data Editing tab, populating `Disc.album_title`/`album_artist`/`CDTrack`s. Compilations use `album_artist = "Various"` with per-track `artist`.
- See `docs/design-notes.md` for the design rationale behind these phases.

### Storage layout
```
/mnt/datastore(dev)/
├── dvd_store/
│   ├── raw/{disc_id}/             # ISO files
│   └── {encode_profile}/{disc_id}/
└── cd_store/
    ├── raw/{disc_id}/track01.wav ...
    └── {encode_profile}/{disc_id}/
```
`encode_profiles.output_subfolder` is the directory name under each store root, so new encoding targets don't require code changes.

## Development phases

- **Phase 1 (done)**: schema, Flask API, React skeleton.
- **Phase 2 (next)**: DVD ripper (`dvdbackup` → ISO), CD ripper (`cdparanoia` → WAV), CDDB/MusicBrainz lookup, candidate selection UI.
- **Phase 3**: audio encoder (WAV → MP3/FLAC), DVD content extraction (main title heuristic → MP4/MKV).
- **Future**: symlink trees from metadata for library browsing.
