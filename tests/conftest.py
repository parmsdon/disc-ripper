"""
Shared pytest fixtures for regression suites.

Creates and migrates the discripper_test database once per test session,
seeds it with reference data (one drive, encode profiles, default settings),
and exposes engine / drive-id / profile-id fixtures consumed by both suites.

The test database is never discripper_dev or discripper_prod: tests are
completely isolated from real data and from each other via per-test rolled-back
transactions on the test DB.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

_TEST_DB_NAME = "discripper_test"
_TEST_ENV = "test"

# ---------------------------------------------------------------------------
# Test-DB setup helpers (run once per session)
# ---------------------------------------------------------------------------

_ENCODE_PROFILES = [
    {
        "name": "DVD Extract",
        "media_type": "dvd",
        "output_folder": "dvd_store/extract",
        "tool": "handbrake",
        "tool_params": '{"quality": 18, "encoder": "x264"}',
        "depends_on_name": None,
        "enabled": True,
        "display_order": 1,
    },
    {
        "name": "DVD Plex",
        "media_type": "dvd",
        "output_folder": "dvd_store/plex",
        "tool": "handbrake",
        "tool_params": '{"preset": "Xbox 1080p30 Surround"}',
        "depends_on_name": "DVD Extract",
        "enabled": True,
        "display_order": 2,
    },
    {
        "name": "DVD iPhone",
        "media_type": "dvd",
        "output_folder": "dvd_store/iphone",
        "tool": "handbrake",
        "tool_params": '{"preset": "Fast 720p30"}',
        "depends_on_name": "DVD Extract",
        "enabled": True,
        "display_order": 3,
    },
    {
        "name": "CD FLAC",
        "media_type": "cd",
        "output_folder": "cd_store/flac",
        "tool": "flac",
        "tool_params": '{"compression": 8}',
        "depends_on_name": None,
        "enabled": True,
        "display_order": 4,
    },
    {
        "name": "CD MP3 320",
        "media_type": "cd",
        "output_folder": "cd_store/mp3_320",
        "tool": "ffmpeg",
        "tool_params": '{"bitrate": "320k", "codec": "libmp3lame"}',
        "depends_on_name": "CD FLAC",
        "enabled": True,
        "display_order": 5,
    },
]

_DEFAULT_SETTINGS = [
    ("max_rippers",               "1"),
    ("fake_rip_mode",             "false"),
    ("fake_dirty_mode",           "false"),
    ("ripping_enabled",           "false"),
    ("ripping_draining",          "false"),
    ("service_status",            "stopped"),
    ("service_command",           ""),
    ("service_heartbeat",         ""),
    ("dvd_encoding_enabled",      "false"),
    ("cd_encoding_enabled",       "false"),
    ("max_dvd_encoders",          "1"),
    ("max_cd_encoders",           "2"),
    ("encoder_service_status",    "stopped"),
    ("encoder_service_command",   ""),
    ("encoder_service_heartbeat", ""),
    ("library_last_generated",    ""),
    ("library_last_stats",        ""),
]


_EXTERNAL_SERVICE_KEYS = ("discord", "discogs", "musicbrainz")


def _write_test_config(dev_cfg: dict) -> None:
    """
    Write config/test.yaml from the dev config, substituting discripper_test
    as the DB name.  Idempotent: safe to call on every test-session startup.
    """
    test_config_path = PROJECT_ROOT / "config" / "test.yaml"
    test_cfg = {
        **dev_cfg,
        "environment": _TEST_ENV,
        "database": {**dev_cfg["database"], "name": _TEST_DB_NAME},
        "drives": [],
        "storage": {
            **dev_cfg.get("storage", {}),
            "rescue_dir": "/tmp/rescue_test",
        },
    }
    # Strip external-service keys that must never fire in tests
    # (Discord webhooks, Discogs API, MusicBrainz contact)
    for key in _EXTERNAL_SERVICE_KEYS:
        test_cfg.pop(key, None)
    with open(test_config_path, "w") as fh:
        yaml.dump(test_cfg, fh, default_flow_style=False, sort_keys=False)


def _assert_no_external_credentials(test_cfg_path: Path) -> None:
    """Fail fast if the test config still contains credentials for external services."""
    with open(test_cfg_path) as fh:
        raw = yaml.safe_load(fh) or {}
    webhook_url = (raw.get("discord") or {}).get("webhook_url", "")
    assert not webhook_url, (
        "Test config must not contain discord.webhook_url — "
        "tests could post to a real Discord channel."
    )
    discogs_token = (raw.get("discogs") or {}).get("token", "")
    assert not discogs_token, (
        "Test config must not contain discogs.token — "
        "tests could call the real Discogs API."
    )
    mb_email = (raw.get("musicbrainz") or {}).get("contact_email", "")
    assert not mb_email, (
        "Test config must not contain musicbrainz.contact_email — "
        "tests could call the real MusicBrainz API."
    )


def _ensure_test_db(dev_cfg: dict) -> None:
    """
    Verify that discripper_test is reachable.  Raises RuntimeError with
    setup instructions if the database does not exist or is inaccessible.

    Creating the database requires superuser access and is a one-time manual
    step — see scripts/run_regression.sh for the command.
    """
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError

    db = dev_cfg["database"]
    test_url = (
        f"postgresql+psycopg2://{db['user']}:{db['password']}"
        f"@{db['host']}:{db['port']}/{_TEST_DB_NAME}"
    )
    engine = create_engine(test_url, pool_pre_ping=False)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError as exc:
        msg = str(exc)
        if "does not exist" in msg or "database" in msg.lower():
            raise RuntimeError(
                f"\n\ndiscripper_test does not exist or is inaccessible.\n"
                f"Create it once (run on {db['host']} as a Postgres superuser):\n\n"
                f"    sudo -u postgres createdb -O {db['user']} {_TEST_DB_NAME}\n\n"
                f"or:\n\n"
                f"    sudo -u postgres psql -c "
                f"'CREATE DATABASE {_TEST_DB_NAME} OWNER {db['user']};'\n\n"
                f"Then re-run the regression suites.\n"
            ) from exc
        raise
    finally:
        engine.dispose()


def _run_migrations() -> None:
    """Run alembic upgrade head against discripper_test (DISCRIPPER_ENV=test)."""
    env = {**os.environ, "DISCRIPPER_ENV": _TEST_ENV}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head failed for test DB:\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


def _seed_test_db(engine) -> None:
    """
    Seed reference data into discripper_test.  Idempotent (upsert / skip-if-exists).

    Inserts:
      - encode profiles (DVD + CD)
      - one test drive  (env='test', active=True)
      - default settings
    """
    from common.models import Drive, EncodeProfile, Setting

    Sess = sessionmaker(bind=engine)
    session = Sess()

    # Encode profiles
    name_to_id: dict[str, int] = {}
    for pdata in _ENCODE_PROFILES:
        depends_on_id = name_to_id.get(pdata["depends_on_name"])
        existing = session.scalar(
            select(EncodeProfile).where(EncodeProfile.name == pdata["name"])
        )
        if not existing:
            row_data = {k: v for k, v in pdata.items() if k != "depends_on_name"}
            row_data["depends_on_profile_id"] = depends_on_id
            existing = EncodeProfile(**row_data)
            session.add(existing)
            session.flush()
        name_to_id[existing.name] = existing.id

    # One test drive
    test_drive = session.scalar(
        select(Drive).where(Drive.env == _TEST_ENV, Drive.active.is_(True))
    )
    if not test_drive:
        test_drive = Drive(
            device_path="/dev/sr_test0",
            label="Drive 1",
            active=True,
            env=_TEST_ENV,
        )
        session.add(test_drive)
        session.flush()

    # Default settings
    for key, value in _DEFAULT_SETTINGS:
        if not session.get(Setting, key):
            session.add(Setting(key=key, value=value))

    session.commit()
    session.close()


# ---------------------------------------------------------------------------
# Session-scoped engine (creates + migrates + seeds the test DB once)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def _test_engine():
    """
    Session-scoped: creates discripper_test, runs migrations, seeds reference
    data.  Returns a SQLAlchemy engine for the test database.
    """
    from common.config import load_config, get_db_url

    dev_cfg = load_config("dev")
    _write_test_config(dev_cfg)
    _assert_no_external_credentials(PROJECT_ROOT / "config" / "test.yaml")
    _ensure_test_db(dev_cfg)
    _run_migrations()

    test_cfg = load_config(_TEST_ENV)
    engine = create_engine(get_db_url(test_cfg))
    _seed_test_db(engine)
    return engine


# ---------------------------------------------------------------------------
# Module-scoped convenience wrappers (consumed by both test suites)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def _engine(_test_engine):
    return _test_engine


@pytest.fixture(scope="module")
def _drive_id(_engine):
    """Return the id of the seeded test drive."""
    from common.models import Drive
    with _engine.connect() as conn:
        row = conn.execute(
            select(Drive.id)
            .where(Drive.env == _TEST_ENV, Drive.active.is_(True))
            .order_by(Drive.id)
            .limit(1)
        ).first()
    assert row is not None, "No test drive in DB — test-DB setup failed"
    return row[0]


@pytest.fixture(scope="module")
def _encode_profile_id(_engine):
    """Return the id of the seeded DVD encode profile."""
    from common.models import EncodeProfile
    with _engine.connect() as conn:
        row = conn.execute(
            select(EncodeProfile.id)
            .where(EncodeProfile.media_type == "dvd", EncodeProfile.enabled.is_(True))
            .order_by(EncodeProfile.id)
            .limit(1)
        ).first()
    assert row is not None, "No enabled DVD encode profile in test DB — setup failed"
    return row[0]


@pytest.fixture(scope="module")
def _cd_profile_id(_engine):
    """Return the id of the seeded CD encode profile."""
    from common.models import EncodeProfile
    with _engine.connect() as conn:
        row = conn.execute(
            select(EncodeProfile.id)
            .where(EncodeProfile.media_type == "cd", EncodeProfile.enabled.is_(True))
            .order_by(EncodeProfile.id)
            .limit(1)
        ).first()
    assert row is not None, "No enabled CD encode profile in test DB — setup failed"
    return row[0]


# ---------------------------------------------------------------------------
# UI regression fixtures (session-scoped; used by test_ui_regression.py)
# ---------------------------------------------------------------------------

_UI_API_PORT = 5099


def _create_ui_flask_app():
    """Create a Flask app that serves both the API and the built frontend dist."""
    import os
    from flask import abort, send_from_directory
    from api.app import create_app as _create_api_app

    os.environ["DISCRIPPER_ENV"] = _TEST_ENV
    app = _create_api_app(_TEST_ENV)
    dist = PROJECT_ROOT / "frontend" / "dist"

    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def _serve_frontend(path):
        if path.startswith("api"):
            abort(404)
        target = dist / path
        if path and target.is_file():
            return send_from_directory(str(dist), path)
        return send_from_directory(str(dist), "index.html")

    return app


@pytest.fixture(scope="session")
def ui_engine(_test_engine):
    """Seed UI fixture data into test DB; clean up after the UI test session."""
    from tests.ui_fixtures import cleanup_ui_fixtures, seed_ui_fixtures

    ui_ids = seed_ui_fixtures(_test_engine)
    yield _test_engine
    cleanup_ui_fixtures(_test_engine, ui_ids)


@pytest.fixture(scope="session")
def ui_server(ui_engine):
    """Build the frontend once, start Flask+frontend on _UI_API_PORT, yield, shutdown."""
    import subprocess
    import threading
    import time
    import urllib.error
    import urllib.request
    from werkzeug.serving import make_server

    # Build the React frontend (idempotent — only rebuilds when source changes).
    build = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(PROJECT_ROOT / "frontend"),
        capture_output=True,
        text=True,
    )
    if build.returncode != 0:
        pytest.fail(f"npm run build failed:\n{build.stderr}")

    app = _create_ui_flask_app()
    server = make_server("127.0.0.1", _UI_API_PORT, app)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    # Wait up to 15 s for the server to accept connections.
    for _ in range(30):
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{_UI_API_PORT}/api/ping", timeout=1
            )
            break
        except (urllib.error.URLError, ConnectionRefusedError):
            time.sleep(0.5)
    else:
        pytest.fail(f"UI test server did not start on port {_UI_API_PORT}")

    yield server
    server.shutdown()


@pytest.fixture(scope="session")
def _ui_playwright():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def _ui_browser(_ui_playwright):
    browser = _ui_playwright.chromium.launch(headless=True)
    yield browser
    browser.close()


_UI_FROZEN_TS_MS = 1796472000000  # 2026-12-05T12:00:00Z
_UI_VIEWPORT = {"width": 1920, "height": 1080}

_UI_FREEZE_SCRIPT = f"""
(function() {{
  // Light theme — must be set before App.jsx calls loadStoredTheme().
  localStorage.setItem('discripper-theme', 'light');

  const FROZEN_TS = {_UI_FROZEN_TS_MS};
  const OrigDate = Date;
  class FrozenDate extends OrigDate {{
    constructor(...a) {{ a.length ? super(...a) : super(FROZEN_TS); }}
    static now() {{ return FROZEN_TS; }}
    static parse(...a) {{ return OrigDate.parse(...a); }}
    static UTC(...a) {{ return OrigDate.UTC(...a); }}
  }}
  globalThis.Date = FrozenDate;
  // Suppress large-interval setIntervals to avoid stale-data re-renders.
  const _origSI = globalThis.setInterval;
  globalThis.setInterval = function(fn, delay, ...args) {{
    if (typeof delay === 'number' && delay >= 500) return 0;
    return _origSI(fn, delay, ...args);
  }};
}})();
"""

_UI_ANIM_SCRIPT = """
document.addEventListener('DOMContentLoaded', function() {
  var s = document.createElement('style');
  s.textContent = '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; animation-delay: 0s !important; }';
  document.head.appendChild(s);
});
"""


@pytest.fixture
def ui_page(_ui_browser, ui_server):
    """Per-test Playwright page with frozen time, 1920×1080, animations disabled."""
    context = _ui_browser.new_context(
        viewport=_UI_VIEWPORT,
        timezone_id="Europe/London",
    )
    page = context.new_page()
    page.add_init_script(_UI_FREEZE_SCRIPT)
    page.add_init_script(_UI_ANIM_SCRIPT)
    yield page
    context.close()
