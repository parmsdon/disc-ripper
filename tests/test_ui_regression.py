"""
UI screenshot regression tests.

Each test navigates to a page, waits for the network to settle, takes a
full-page 1920×1080 screenshot, and compares it to the committed baseline
in tests/ui_baselines/.

Baseline creation:
  First run: baseline does not exist → screenshot is saved as the new baseline,
  test is skipped with a note.  Re-run to compare.

Updating baselines:
  Run  scripts/update_ui_baselines.sh  (must be listed and approved in the plan).
  That script deletes all baselines and re-runs this file to regenerate them.

Tolerance:
  Up to TOLERANCE (2) per-channel difference is allowed per pixel.
  The test fails if more than FAIL_PCT (0.1%) of pixels exceed that tolerance.
"""

import io
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

BASELINES = Path(__file__).parent / "ui_baselines"
TOLERANCE = 2        # max per-channel absolute difference (0–255)
FAIL_PCT = 0.001     # 0.1 % of total pixels
_UI_API_PORT = 5099
BASE_URL = f"http://127.0.0.1:{_UI_API_PORT}"


# ---------------------------------------------------------------------------
# Screenshot comparison helper
# ---------------------------------------------------------------------------

def assert_screenshot_matches(page, name: str, full_page: bool = True):
    """Take a screenshot of `page` and compare against the stored baseline."""
    from PIL import Image
    import numpy as np

    actual_bytes = page.screenshot(full_page=full_page)
    actual = Image.open(io.BytesIO(actual_bytes)).convert("RGB")

    BASELINES.mkdir(parents=True, exist_ok=True)
    baseline_path = BASELINES / f"{name}.png"

    if not baseline_path.exists():
        actual.save(str(baseline_path))
        pytest.skip(f"Baseline created: {name}.png — rerun to compare")

    baseline = Image.open(str(baseline_path)).convert("RGB")

    if actual.size != baseline.size:
        actual.save(str(BASELINES / f"{name}_actual.png"))
        pytest.fail(
            f"{name}: size mismatch — actual {actual.size} vs baseline {baseline.size}"
        )

    arr_a = np.array(actual, dtype=np.int16)
    arr_b = np.array(baseline, dtype=np.int16)
    diff = np.abs(arr_a - arr_b)
    failing = int(np.sum(np.any(diff > TOLERANCE, axis=-1)))
    total = actual.width * actual.height
    pct = failing / total

    if pct > FAIL_PCT:
        actual.save(str(BASELINES / f"{name}_actual.png"))
        pytest.fail(
            f"{name}: {failing}/{total} pixels differ (channel delta > {TOLERANCE}), "
            f"{pct:.4%} > threshold {FAIL_PCT:.4%}"
        )


def _goto_and_wait(page, path: str):
    page.goto(f"{BASE_URL}{path}")
    page.wait_for_load_state("networkidle")


# ---------------------------------------------------------------------------
# Drive Status
# ---------------------------------------------------------------------------

def test_drive_status(ui_page):
    _goto_and_wait(ui_page, "/drive-status")
    assert_screenshot_matches(ui_page, "drive_status")


# ---------------------------------------------------------------------------
# DVD Catalogue — default, ripped-only, unmatched
# ---------------------------------------------------------------------------

def test_dvd_catalogue_default(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    assert_screenshot_matches(ui_page, "dvd_catalogue_default")


def test_dvd_catalogue_ripped_only(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    # Click the "Ripped" filter button (exact=True avoids matching "Unripped")
    ui_page.get_by_role("button", name="Ripped", exact=True).click()
    ui_page.wait_for_load_state("networkidle")
    assert_screenshot_matches(ui_page, "dvd_catalogue_ripped")


def test_dvd_catalogue_unmatched(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    # Click the "Unmatched" filter button (exact=True)
    ui_page.get_by_role("button", name="Unmatched", exact=True).click()
    ui_page.wait_for_load_state("networkidle")
    assert_screenshot_matches(ui_page, "dvd_catalogue_unmatched")


# ---------------------------------------------------------------------------
# CD Catalogue
# ---------------------------------------------------------------------------

def test_cd_catalogue(ui_page):
    _goto_and_wait(ui_page, "/cd-catalogue")
    assert_screenshot_matches(ui_page, "cd_catalogue")


# ---------------------------------------------------------------------------
# Identification (Data Editing tab)
# ---------------------------------------------------------------------------

def test_identification(ui_page):
    _goto_and_wait(ui_page, "/data-editing")
    assert_screenshot_matches(ui_page, "identification")


# ---------------------------------------------------------------------------
# DVD Encoders
# ---------------------------------------------------------------------------

def test_dvd_encoders(ui_page):
    _goto_and_wait(ui_page, "/dvd-encoders")
    assert_screenshot_matches(ui_page, "dvd_encoders")


# ---------------------------------------------------------------------------
# CD Encoders
# ---------------------------------------------------------------------------

def test_cd_encoders(ui_page):
    _goto_and_wait(ui_page, "/cd-encoders")
    assert_screenshot_matches(ui_page, "cd_encoders")


# ---------------------------------------------------------------------------
# Health (DbHealth tab)
# ---------------------------------------------------------------------------

def test_health(ui_page):
    _goto_and_wait(ui_page, "/db-health")
    assert_screenshot_matches(ui_page, "health")


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

def test_audit(ui_page):
    _goto_and_wait(ui_page, "/audit")
    assert_screenshot_matches(ui_page, "audit")


# ---------------------------------------------------------------------------
# Drive Health
# ---------------------------------------------------------------------------

def test_drive_health(ui_page):
    _goto_and_wait(ui_page, "/drive-health")
    assert_screenshot_matches(ui_page, "drive_health")


# ---------------------------------------------------------------------------
# Discord board — text snapshot (no screenshot)
# ---------------------------------------------------------------------------

def test_discord_board_text(ui_engine):
    """
    Calls disc_status_text helpers for every seeded drive's current disc and
    compares the output against a committed text baseline.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker

    from common.models import Disc, DiscStatus, Drive, JobStatus, RipJob
    from ripper_service.disc_status_text import discord_rip_status, rip_detail

    _ACTIVE = [
        DiscStatus.queued, DiscStatus.ripping, DiscStatus.building,
        DiscStatus.identifying, DiscStatus.ripped, DiscStatus.encoding,
        DiscStatus.done, DiscStatus.error, DiscStatus.protected,
        DiscStatus.cancelled,
    ]

    Sess = sessionmaker(bind=ui_engine)
    session = Sess()

    lines = []
    drives = session.scalars(
        select(Drive)
        .where(Drive.env == "test", Drive.label.like("UI Drive%"))
        .order_by(Drive.label)
    ).all()

    for drive in drives:
        disc = session.scalars(
            select(Disc)
            .where(Disc.drive_id == drive.id, Disc.status.in_(_ACTIVE))
            .order_by(Disc.id.desc())
            .limit(1)
        ).first()
        if disc is None:
            lines.append(f"{drive.label}: idle")
            continue

        rip_job = session.scalars(
            select(RipJob)
            .where(
                RipJob.disc_id == disc.id,
                RipJob.status.in_([JobStatus.running, JobStatus.queued]),
            )
            .order_by(RipJob.created_at.desc())
            .limit(1)
        ).first()

        detail = rip_detail(disc, rip_job)
        short = discord_rip_status(disc)
        lines.append(f"{drive.label}: {detail} | {short}")

    session.close()

    actual_text = "\n".join(lines)
    baseline_path = BASELINES / "discord_board.txt"

    if not baseline_path.exists():
        BASELINES.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(actual_text)
        pytest.skip("Discord board text baseline created — rerun to compare")

    expected = baseline_path.read_text()
    assert actual_text == expected, (
        f"Discord board text differs.\n"
        f"--- expected ---\n{expected}\n"
        f"--- actual ---\n{actual_text}"
    )
