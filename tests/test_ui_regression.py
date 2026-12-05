"""
UI screenshot regression tests.

Each test navigates to a page, waits for the network to settle and all
"Loading…" indicators to disappear, takes a full-page 1920×1080 screenshot,
and compares it to the committed baseline.

Baseline directories:
  Normal run:  tests/ui_baselines/        (committed, compared against)
  Review run:  tests/ui_baselines_review/ (new captures for human review)

Set REVIEW_BASELINES=1 to generate into ui_baselines_review/ without touching
the committed baselines.  After approval, run scripts/update_ui_baselines.sh
to promote review → committed.

Tolerance:
  Up to TOLERANCE (2) per-channel difference is allowed per pixel.
  The test fails if more than FAIL_PCT (0.1%) of pixels exceed that tolerance.
"""

import io
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

_REVIEW_MODE = os.environ.get("REVIEW_BASELINES") == "1"
BASELINES = Path(__file__).parent / (
    "ui_baselines_review" if _REVIEW_MODE else "ui_baselines"
)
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
    """Navigate to path, wait for network idle and no Loading… text."""
    page.goto(f"{BASE_URL}{path}")
    page.wait_for_load_state("networkidle")
    # Wait for any "Loading…" indicator to clear
    page.wait_for_function(
        "() => !document.body.innerText.includes('Loading…')",
        timeout=10000,
    )


def _click_filter_and_wait(page, button_text: str):
    """Click a filter button, wait for network idle and content to load."""
    page.get_by_role("button", name=button_text, exact=True).click()
    page.wait_for_load_state("networkidle")
    page.wait_for_function(
        "() => !document.body.innerText.includes('Loading…')",
        timeout=10000,
    )


# ---------------------------------------------------------------------------
# Drive Status
# ---------------------------------------------------------------------------

def test_drive_status(ui_page):
    _goto_and_wait(ui_page, "/drive-status")
    # All 10 fixture drives should be visible
    assert ui_page.locator("text=Drive 1").count() >= 1
    assert_screenshot_matches(ui_page, "drive_status")


# ---------------------------------------------------------------------------
# DVD Catalogue — default, ripped-only, unmatched
# ---------------------------------------------------------------------------

def test_dvd_catalogue_default(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    # Confirm page has content (not still Loading)
    assert ui_page.locator("text=Gladiator").count() >= 1
    assert_screenshot_matches(ui_page, "dvd_catalogue_default")


def test_dvd_catalogue_ripped_only(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    _click_filter_and_wait(ui_page, "Ripped")
    # Row-level "Unripped" badge (class "status-pill running") must be absent.
    # The filter buttons themselves stay on-screen, so we target the badge span.
    assert ui_page.locator(".status-pill.running", has_text="Unripped").count() == 0, \
        "Ripped filter must not show any Unripped row badges"
    # Must show at least one ripped entry
    assert ui_page.locator(".quality-badge").count() >= 1
    assert_screenshot_matches(ui_page, "dvd_catalogue_ripped")


def test_dvd_catalogue_unmatched(ui_page):
    _goto_and_wait(ui_page, "/dvd-catalogue")
    _click_filter_and_wait(ui_page, "Unmatched")
    # Row-level "Matched" badge (class "status-pill good") must be absent.
    # The filter buttons themselves stay on-screen, so we target the badge span.
    assert ui_page.locator(".status-pill.good", has_text="Matched").count() == 0, \
        "Unmatched filter must not show any Matched row badges"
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
    # Identification queue must have loaded (not empty-state from Loading)
    assert ui_page.locator("text=Identification Queue").count() >= 1
    # Must show at least the confirmed DVDs waiting for catalog
    assert ui_page.locator("button", has_text="Identify").count() >= 1, \
        "Expected at least one disc with an Identify button"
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
    # Audit log grows with each run, so take a viewport-only shot (not full_page)
    # to get a stable 1920×1080 capture regardless of table length.
    assert_screenshot_matches(ui_page, "audit", full_page=False)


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
    # UI fixture drives have labels "Drive N"; sort numerically via label
    drives = session.scalars(
        select(Drive)
        .where(Drive.env == "test", Drive.active.is_(True))
        .order_by(Drive.id)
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
    BASELINES.mkdir(parents=True, exist_ok=True)
    baseline_path = BASELINES / "discord_board.txt"

    if not baseline_path.exists():
        baseline_path.write_text(actual_text)
        pytest.skip("Discord board text baseline created — rerun to compare")

    expected = baseline_path.read_text()
    assert actual_text == expected, (
        f"Discord board text differs.\n"
        f"--- expected ---\n{expected}\n"
        f"--- actual ---\n{actual_text}"
    )
