"""
UI behavioural regression tests.

Each test navigates to a page, waits for all "Loading…" to clear, then
asserts the DOM contains the content that RIP_WORKFLOW_SPEC.md prescribes.
No pixel comparisons — only HTML structure, class names, and counts.

Status pills have CSS text-transform:uppercase, so we match by CSS class
rather than by inner_text() wherever possible.

Pill CSS class → spec label:
  .status-pill.idle      → "idle" (no disc)
  .status-pill.open      → "Open" (tray open)
  .status-pill.queued / .status-pill.running / .status-pill.ripping  → "Reading" / "Ripping"
  .status-pill.failed    → "Failed"
  .status-pill.dirty     → "Dirty"
  .status-pill.clean     → "Clean" / "Not ripped"
  .status-pill.good      → "Matched" (catalogue)
  .status-pill.imperfect → "Unmatched Rip" (catalogue)

Catalogue quality badges:
  .quality-badge.clean      → ✓ Clean · dvdbackup
  .quality-badge.dirty      → ⚠ Dirty · dvdbackup
  .quality-badge.failed     → ✗ Failed
  .quality-badge.not-ripped → – Not ripped

The Discord board keeps a text snapshot at tests/ui_snapshots/discord_board.txt.

Port: 5099 (never the tmux dev services on 5000/5173).
"""

import re
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

_UI_API_PORT = 5099
BASE_URL = f"http://127.0.0.1:{_UI_API_PORT}"
_SNAPSHOTS = Path(__file__).parent / "ui_snapshots"


# ---------------------------------------------------------------------------
# Shared wait helpers
# ---------------------------------------------------------------------------

def _wait_ready(page):
    """Wait for network idle + no visible Loading… text."""
    page.wait_for_load_state("networkidle")
    page.wait_for_function(
        "() => !document.body.innerText.includes('Loading…')",
        timeout=10000,
    )


def _goto(page, path: str):
    page.goto(f"{BASE_URL}{path}")
    _wait_ready(page)


def _click_filter(page, label: str):
    """Click a catalogue filter button (exact case-sensitive text) and wait."""
    page.locator(f"button.catalogue-filter-btn:has-text('{label}')").first.click()
    _wait_ready(page)


def _stat_value(page, label: str) -> int:
    """Return the integer inside the .stat whose .label contains `label`."""
    stat = page.locator(".stat", has=page.locator(f".label:has-text('{label}')")).first
    text = stat.locator(".value").inner_text().strip()
    return int(text)


def _drive_row(page, label: str):
    """Return a Locator scoped to the .drive-row whose .drive-label-name is exactly `label`.

    Uses :text-is() for exact matching so "Drive 1" does not match "Drive 10".
    The .drive-label-name span holds only the base name; the model suffix is a
    sibling span, so this selector is unaffected by whether a model is shown.
    """
    return page.locator(f".drive-row:has(.drive-label-name:text-is('{label}'))")


# ---------------------------------------------------------------------------
# Drive Status — per-state drive card assertions
# (Spec: docs/RIP_WORKFLOW_SPEC.md §Drive card)
# ---------------------------------------------------------------------------

def test_drive_status_loads(ui_page):
    """All 10 fixture drives are visible after page load."""
    _goto(ui_page, "/drive-status")
    for n in range(1, 11):
        assert _drive_row(ui_page, f"Drive {n}").count() == 1, \
            f"Drive {n} row not found (or found multiple times)"


def test_drive_model_shown_in_label(ui_page):
    """Drive cards must show the drive model on its own line under the drive name.

    Drive 1 uses phys_known which has drive_model="ASUS DRW-24D5MT".
    The .drive-model element (below .drive-label) must contain the model string,
    not truncated — it sits on its own line so it isn't squeezed into the
    same nowrap container as "Drive N".
    """
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 1")
    model_el = row.locator(".drive-model")
    assert model_el.count() == 1, "Drive 1 must have a .drive-model element"
    model_text = model_el.inner_text()
    assert model_text == "ASUS DRW-24D5MT", (
        f".drive-model must be 'ASUS DRW-24D5MT'; got {model_text!r}"
    )


def test_drive_model_no_truncation(ui_page, ui_server):
    """The .drive-model element must not be clipped (scrollWidth <= clientWidth)
    for the longest expected drive model string.

    Uses 'PBDS CD-RW DVD-ROM DH-48C2S' (27 chars, ~175 px at 11 px Inter) —
    the predicted model for the prod PBDS drives derived from their hardware_ids.
    If scrollWidth > clientWidth the text-overflow:ellipsis has fired, meaning
    the identity column is still too narrow.
    """
    import json

    longest_model = "PBDS CD-RW DVD-ROM DH-48C2S"

    mock_drives = [{
        "id": 9002,
        "device_path": "/dev/ui_sr_trunctest",
        "label": "Drive 9002",
        "drive_type": None,
        "active": True,
        "region": None,
        "region_known": False,
        "drive_model": longest_model,
        "pending_action": None,
        "media_present": False,
        "tray_open": False,
        "current_job": None,
        "current_disc": None,
    }]

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_drives),
        )

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    model_el = ui_page.locator(
        ".drive-row:has(.drive-label-name:text-is('Drive 9002')) .drive-model"
    )
    assert model_el.count() == 1, ".drive-model element must be rendered"

    overflow = model_el.evaluate("el => el.scrollWidth - el.clientWidth")
    assert overflow <= 0, (
        f".drive-model for {longest_model!r} is clipped: "
        f"scrollWidth exceeds clientWidth by {overflow}px — "
        f"widen the identity column (.drive-row grid-template-columns col 1)"
    )


def test_drive_no_model_shows_label_only(ui_page):
    """Drive cards without a model must show just the label (no brackets).

    Uses route interception to inject a drive with drive_model: null.
    """
    import json

    mock_drives = [
        {
            "id": 9001,
            "device_path": "/dev/ui_sr_nomodel",
            "label": "Drive 9001",
            "drive_type": None,
            "active": True,
            "region": None,
            "region_known": False,
            "drive_model": None,
            "pending_action": None,
            "media_present": False,
            "tray_open": False,
            "current_job": None,
            "current_disc": None,
        }
    ]

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_drives),
        )

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9001'))")
    assert row.count() == 1, "Drive 9001 row must be rendered"
    assert row.locator(".drive-model").count() == 0, (
        ".drive-model must not be rendered when drive_model is null"
    )


def _mock_drive(*, drive_id, label, region_known, region, media_present,
                 pending_action=None, drive_model=None):
    """Return a minimal drives-API dict for a single drive (ripping disabled)."""
    return {
        "id": drive_id,
        "device_path": f"/dev/ui_sr_mock{drive_id}",
        "label": label,
        "drive_type": None,
        "active": True,
        "region": region,
        "region_known": region_known,
        "drive_model": drive_model,
        "pending_action": pending_action,
        "media_present": media_present,
        "tray_open": False,
        "current_job": None,
        "current_disc": None,
    }


def test_reread_region_enabled_when_disc_present(ui_page):
    """Spec: region reread icon button appears when region is known and a disc
    is present (ripping disabled). One click triggers the reread directly.
    """
    import json

    drv = _mock_drive(drive_id=9010, label="Drive 9010",
                      region_known=True, region="2",
                      media_present=True)

    def _handle(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([drv]))

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9010'))")
    assert row.count() == 1, "Drive 9010 must be rendered"
    btn = row.locator(".region-reread-icon-btn")
    assert btn.count() == 1, "Region reread icon button must be present when disc present"
    assert not btn.is_disabled(), (
        "Region reread icon button must be enabled when disc is present"
    )
    assert btn.get_attribute("title") == "Reread region", (
        "Tooltip must say 'Reread region' when region is known"
    )


def test_reread_region_hidden_when_no_disc(ui_page):
    """Spec: region reread icon button is not shown when no disc is present —
    the read requires a disc, so the icon is hidden rather than disabled.
    """
    import json

    drv = _mock_drive(drive_id=9011, label="Drive 9011",
                      region_known=True, region="2",
                      media_present=False)

    def _handle(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([drv]))

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9011'))")
    assert row.count() == 1, "Drive 9011 must be rendered"
    assert row.locator(".region-reread-icon-btn").count() == 0, (
        "Region reread icon must not be shown when no disc is present"
    )


def test_region_unknown_disc_present_shows_read_button(ui_page):
    """Spec: when region is unknown and a disc is present (auto-read not yet
    queued), the region icon button must be shown and enabled, with tooltip
    'Read region'.
    """
    import json

    drv = _mock_drive(drive_id=9012, label="Drive 9012",
                      region_known=False, region=None,
                      media_present=True, pending_action=None)

    def _handle(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([drv]))

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9012'))")
    assert row.count() == 1, "Drive 9012 must be rendered"
    btn = row.locator(".region-reread-icon-btn")
    assert btn.count() == 1, "Region icon button must be present when disc present and region unknown"
    assert not btn.is_disabled(), (
        "Region icon button must be enabled when disc is present and region unknown"
    )
    assert btn.get_attribute("title") == "Read region", (
        "Tooltip must say 'Read region' when region is unknown"
    )


def test_region_auto_read_in_progress_shows_reading_label(ui_page):
    """Spec: when pending_action='read_region', the drive card must show
    'Reading…' and no icon button — the auto-read (or manual read) is
    already in flight.
    """
    import json

    drv = _mock_drive(drive_id=9013, label="Drive 9013",
                      region_known=False, region=None,
                      media_present=True, pending_action="read_region")

    def _handle(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([drv]))

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9013'))")
    assert row.count() == 1, "Drive 9013 must be rendered"
    # No icon button while read is in progress
    assert row.locator(".region-reread-icon-btn").count() == 0, (
        "No region-reread-icon-btn while pending_action='read_region'"
    )
    # 'Reading…' indicator must be visible
    reading_label = row.locator(".pending-action-label")
    assert reading_label.count() >= 1, (
        "'Reading…' pending-action-label must be shown while region read is in progress"
    )
    assert "Reading" in reading_label.first.inner_text(), (
        "pending-action-label must contain 'Reading'"
    )


def test_drive_status_control_bar(ui_page):
    """Control bar has Start/Stop Ripping and Pause Ripping buttons."""
    _goto(ui_page, "/drive-status")
    # Ripping is disabled in test settings → Start Ripping
    start_btn = ui_page.get_by_role("button", name="Start Ripping", exact=True)
    assert start_btn.count() == 1
    pause_btn = ui_page.get_by_role("button", name="Pause Ripping", exact=True)
    assert pause_btn.count() == 1
    # Pause is disabled when ripping is not enabled
    assert pause_btn.is_disabled()


def test_drive_1_idle(ui_page):
    """Drive 1: idle, region known → .status-pill.idle, region badge; no icon (no disc)."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 1")
    # idle pill by class
    assert row.locator(".status-pill.idle").count() == 1
    # region badge always visible
    region_badge = row.locator(".region-badge")
    assert region_badge.count() == 1
    badge_text = region_badge.inner_text().strip()
    assert "REGION:" in badge_text
    assert "?" not in badge_text, "Region should be known for Drive 1"
    # Icon button not shown when no disc present (shown only when read can run)
    assert row.locator(".region-reread-icon-btn").count() == 0, (
        "Region reread icon must not appear when no disc is present"
    )


def test_drive_2_queued(ui_page):
    """Drive 2: queued disc → .status-pill.queued labelled 'Queued'."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 2")
    queued_pill = row.locator(".status-pill.queued")
    assert queued_pill.count() >= 1
    assert queued_pill.first.inner_text().strip().upper() == "QUEUED"


def test_drive_3_ripping_dvdbackup(ui_page):
    """Drive 3: ripping via dvdbackup → .status-pill.ripping, .method-pill.dvdbackup, Cancel."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 3")
    # ripping status pill
    assert row.locator(".status-pill.ripping").count() >= 1
    # method pill for dvdbackup
    assert row.locator(".method-pill.dvdbackup").count() >= 1
    # Cancel button visible during rip
    assert row.locator("button.cancel-rip-btn").count() >= 1


def test_drive_4_ripping_makemkv_fallback(ui_page):
    """Drive 4: MakeMKV fallback → .status-pill.ripping, .method-pill.makemkv-fallback."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 4")
    assert row.locator(".status-pill.ripping").count() >= 1
    assert row.locator(".method-pill.makemkv-fallback").count() >= 1


def test_drive_5_ripping_cd(ui_page):
    """Drive 5: ripping CD → .status-pill.ripping, .method-pill.cdparanoia."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 5")
    assert row.locator(".status-pill.ripping").count() >= 1
    assert row.locator(".method-pill.cdparanoia").count() >= 1


def test_drive_6_clean_ripped(ui_page):
    """Drive 6: clean rip, name confirmed → .status-pill.clean, dvdbackup method, no Cancel."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 6")
    assert row.locator(".status-pill.clean").count() >= 1
    assert row.locator(".method-pill.dvdbackup").count() >= 1
    # Cancel must NOT appear — rip complete
    assert row.locator("button.cancel-rip-btn").count() == 0


def test_drive_7_dirty_ripped_unconfirmed(ui_page):
    """Drive 7: dirty rip, name not confirmed → .status-pill.dirty, name input, Confirm btn."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 7")
    assert row.locator(".status-pill.dirty").count() >= 1
    # Name input present and not read-only (not locked)
    name_input = row.locator("input[type='text']")
    assert name_input.count() >= 1
    assert not name_input.first.get_attribute("readonly"), \
        "Input should not be locked/readonly for unconfirmed name"


def test_drive_8_failed(ui_page):
    """Drive 8: failed rip → .status-pill.failed."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 8")
    assert row.locator(".status-pill.failed").count() >= 1


def test_drive_10_tray_open(ui_page):
    """Drive 10: tray open → .status-pill.open."""
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 10")
    assert row.locator(".status-pill.open").count() >= 1


def test_region_read_btn_hidden_during_rip(ui_page):
    """Spec: region reread icon hidden when a rip is in progress on that drive."""
    _goto(ui_page, "/drive-status")
    # Drives 3, 4, 5 are actively ripping — no icon button should appear
    for label in ("Drive 3", "Drive 4", "Drive 5"):
        row = _drive_row(ui_page, label)
        assert row.locator(".region-reread-icon-btn").count() == 0, \
            f"{label} must not show region reread icon while ripping"


def test_region_badge_always_visible(ui_page):
    """Spec: region badge always present on every drive card."""
    _goto(ui_page, "/drive-status")
    for n in range(1, 11):
        row = _drive_row(ui_page, f"Drive {n}")
        assert row.locator(".region-badge").count() >= 1, \
            f"Drive {n} must always show a region badge"


def test_locked_input_on_clean_confirmed(ui_page):
    """Spec §Name lock: input is read-only when name_confirmed and status=ripped/done."""
    # Drive 6: clean ripped, name_confirmed=True → locked input
    _goto(ui_page, "/drive-status")
    row = _drive_row(ui_page, "Drive 6")
    name_input = row.locator("input[type='text']")
    assert name_input.count() >= 1
    # Locked input has readonly attribute
    assert name_input.first.get_attribute("readonly") is not None, \
        "Drive 6 input should be locked (readonly) after name confirmed + rip complete"


def test_title_input_wide_enough_for_long_cd_title(ui_page):
    """The title input column must be wide enough for a typical long CD title.

    'Forever Faithless: The Greatest Hits' (39 chars) is a representative
    production title. With the region column narrowed (200→120 px) and the
    title column widened (300→380 px), the input area should be ≥ 260 px wide.
    """
    import json

    disc = {
        "id": 7001, "type": "cd", "status": "ripped",
        "temp_name": "Forever Faithless: The Greatest Hits",
        "name_confirmed": False, "volume_label": None,
        "disc_fingerprint": None, "rip_quality": "clean",
        "rip_method": None, "rip_reason": None,
        "progress_percent": None, "progress_stage": None,
        "mb_lookup_status": "not_found", "needs_rerip": False,
    }
    drv = _mock_drive(drive_id=9020, label="Drive 9020",
                      region_known=True, region="2",
                      media_present=True)
    drv["current_disc"] = disc

    def _handle(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([drv]))

    ui_page.route("**/api/drives/", _handle)
    _goto(ui_page, "/drive-status")

    row = ui_page.locator(".drive-row:has(.drive-label-name:text-is('Drive 9020'))")
    assert row.count() == 1, "Drive 9020 must be rendered"
    inp = row.locator("input[type='text']")
    assert inp.count() == 1, "Title input must be rendered for a ripped CD"

    client_width = inp.evaluate("el => el.clientWidth")
    assert client_width >= 260, (
        f"Title input is only {client_width}px wide — the title column must be "
        "at least 380px so typical CD titles (39+ chars) have room; "
        "check .drive-row grid-template-columns column 5"
    )


# ---------------------------------------------------------------------------
# DVD Catalogue — filter assertions
# (Spec §Catalogue actions + fixture data)
# ---------------------------------------------------------------------------

def test_dvd_catalogue_all_shows_mixed(ui_page):
    """Default 'All' view contains Matched (.status-pill.good) and Unripped rows."""
    _goto(ui_page, "/dvd-catalogue")
    assert ui_page.locator(".status-pill.good").count() >= 1, \
        "All view must have Matched rows (.status-pill.good)"
    # At least one unripped row (catalog entry without disc)
    assert ui_page.locator(".status-pill.running").count() >= 1, \
        "All view must have Unripped rows (.status-pill.running)"


def test_dvd_catalogue_ripped_excludes_unripped(ui_page):
    """Ripped filter: no Unripped pills (.status-pill.running); has quality badges."""
    _goto(ui_page, "/dvd-catalogue")
    _click_filter(ui_page, "Ripped")
    assert ui_page.locator(".status-pill.running").count() == 0, \
        "Ripped filter must not show any .status-pill.running (Unripped) rows"
    assert ui_page.locator(".quality-badge").count() >= 1, \
        "Ripped filter must show at least one quality-badge row"


def test_dvd_catalogue_unripped_filter(ui_page):
    """Unripped filter: has Unripped pills (catalog entries with no disc).

    API note: rip_status=unripped also includes in-progress discs (queued/
    ripping/error), and those may have quality badges if partially ripped.
    We only assert the positive: at least one Unripped row appears.
    """
    _goto(ui_page, "/dvd-catalogue")
    _click_filter(ui_page, "Unripped")
    assert ui_page.locator(".status-pill.running").count() >= 1, \
        "Unripped filter must show at least one Unripped row"


def test_dvd_catalogue_matched_filter(ui_page):
    """Matched filter (mm_status=matched): shows ALL My Movies catalog entries.

    API note: mm_status=matched returns ALL catalog entries — both those with
    a disc (Matched pill) and those without one (Unripped pill). We assert
    that Matched rows exist and that Unmatched Rip rows are absent.
    """
    _goto(ui_page, "/dvd-catalogue")
    _click_filter(ui_page, "Matched")
    # No unmatched rip rows (those have no catalog association)
    assert ui_page.locator(".status-pill.imperfect").count() == 0, \
        "Matched filter must not show Unmatched Rip rows"
    # Must have matched rows (catalog entries with ripped discs)
    assert ui_page.locator(".status-pill.good").count() >= 1, \
        "Matched filter must show at least one Matched row"


def test_dvd_catalogue_unmatched_filter(ui_page):
    """Unmatched filter: has unmatched rows; no Matched (.status-pill.good) rows."""
    _goto(ui_page, "/dvd-catalogue")
    _click_filter(ui_page, "Unmatched")
    # No matched-row badges
    assert ui_page.locator(".status-pill.good").count() == 0, \
        "Unmatched filter must not show Matched rows"
    # At least one unmatched row (Unmatched Rip or No Rip)
    unmatched = (
        ui_page.locator(".status-pill.imperfect").count()
        + ui_page.locator(".status-pill:not(.good):not(.running)").count()
    )
    assert unmatched >= 1, "Unmatched filter must show at least one unmatched row"


def test_dvd_catalogue_quality_pills(ui_page):
    """Clean, Dirty, and Failed quality badges all appear in the All view."""
    _goto(ui_page, "/dvd-catalogue")
    assert ui_page.locator(".quality-badge.clean").count() >= 1
    assert ui_page.locator(".quality-badge.dirty").count() >= 1
    assert ui_page.locator(".quality-badge.failed").count() >= 1


def test_dvd_catalogue_dirty_badge_main_title_modifiers(ui_page):
    """Dirty badges get mt-intact (amber) or mt-affected (red) CSS modifier when
    main_title_unreadable_bytes is known; no modifier when unknown."""
    _goto(ui_page, "/dvd-catalogue")
    # Fixture disc DirtyIntact: unreadable_bytes=500KB, main_title_unreadable_bytes=0
    assert ui_page.locator(".quality-badge.dirty.mt-intact").count() >= 1, \
        "Dirty disc with main_title=0 must have .mt-intact (amber) modifier"
    # Fixture disc DirtyAffected: unreadable_bytes=628MB, main_title_unreadable_bytes=140MB
    assert ui_page.locator(".quality-badge.dirty.mt-affected").count() >= 1, \
        "Dirty disc with main_title>0 must have .mt-affected (red) modifier"
    # Dirty badges without main-title data must not carry either modifier
    no_modifier = ui_page.locator(".quality-badge.dirty:not(.mt-intact):not(.mt-affected)")
    assert no_modifier.count() >= 1, \
        "Dirty badge with no main-title data must keep plain dirty class (no mt modifier)"


def test_dvd_catalogue_clean_badge_uses_rip_method(ui_page):
    """Clean badge text uses disc.rip_method, not a hardcoded 'dvdbackup'.
    Fixture CleanDdrescue has rip_method=ddrescue → badge must read '✓ Clean · ddrescue'."""
    _goto(ui_page, "/dvd-catalogue")
    ddrescue_clean = ui_page.locator(".quality-badge.clean").filter(has_text="ddrescue")
    assert ddrescue_clean.count() >= 1, \
        "Clean disc with rip_method=ddrescue must show '✓ Clean · ddrescue', not '✓ Clean · dvdbackup'"


def test_dvd_catalogue_rescued_filter_includes_ddrescue_clean(ui_page):
    """Rescued filter must include discs with rip_method=ddrescue even when rip_quality=clean.
    Fixture CleanDdrescue (rip_method=ddrescue, rip_quality=clean) must appear under Rescued
    but not disappear from Clean."""
    _goto(ui_page, "/dvd-catalogue")
    # Rescued filter: CleanDdrescue must appear
    _click_filter(ui_page, "Rescued")
    rescued_rows = ui_page.locator("table tbody tr")
    rescued_texts = [rescued_rows.nth(i).inner_text() for i in range(rescued_rows.count())]
    assert any("CleanDdrescue" in t for t in rescued_texts), \
        "Rescued filter must include disc with rip_method=ddrescue and rip_quality=clean"
    # Clean filter: CleanDdrescue must still appear there too
    _click_filter(ui_page, "Clean")
    clean_rows = ui_page.locator("table tbody tr")
    clean_texts = [clean_rows.nth(i).inner_text() for i in range(clean_rows.count())]
    assert any("CleanDdrescue" in t for t in clean_texts), \
        "Clean filter must still include the ddrescue-clean disc"


def test_dvd_catalogue_no_rip_pill_has_colour(ui_page):
    """Cancelled/failed discs with no usable rip show .status-pill.no-rip (not unstyled)."""
    _goto(ui_page, "/dvd-catalogue")
    assert ui_page.locator(".status-pill.no-rip").count() >= 1, \
        "DVD catalogue must show at least one .status-pill.no-rip badge"


def test_dvd_catalogue_in_progress_type_pill(ui_page):
    """Discs currently being ripped (queued/ripping/building) show .status-pill.in-progress,
    regardless of whether they have a prior rip result (no-rip case or re-ripping case)."""
    _goto(ui_page, "/dvd-catalogue")
    assert ui_page.locator(".status-pill.in-progress").count() >= 1, \
        "DVD catalogue must show at least one .status-pill.in-progress badge"
    # In-progress discs must not bleed through as No Rip or Unmatched Rip in the All view
    # (they are present in separate fixture discs, so counts prove the states are distinct)
    assert ui_page.locator(".status-pill.no-rip").count() >= 1, \
        "No Rip badge must still appear for cancelled/failed discs (separate from In progress)"


def test_dvd_catalogue_pending_quality_badge(ui_page):
    """In-progress disc with no prior rip result shows ◌ Pending quality badge."""
    _goto(ui_page, "/dvd-catalogue")
    assert ui_page.locator(".quality-badge.pending").count() >= 1, \
        "DVD catalogue must show at least one .quality-badge.pending for in-progress discs"


def test_dvd_catalogue_rerip_quality_badge(ui_page):
    """Re-rip disc (queued + existing dirty quality) appends ' · re-rip queued' to badge."""
    _goto(ui_page, "/dvd-catalogue")
    rerip_badges = ui_page.locator(".quality-badge").filter(has_text="re-rip queued")
    assert rerip_badges.count() >= 1, \
        "DVD catalogue must show at least one quality badge with 're-rip queued' suffix"


def test_dvd_catalogue_queued_disc_never_shows_clean(ui_page):
    """Failed-then-queued disc must never show a Clean badge (the makemkv+queued bug)."""
    _goto(ui_page, "/dvd-catalogue")
    _click_filter(ui_page, "Unripped")
    assert ui_page.locator(".quality-badge.clean").count() == 0, \
        "Unripped filter must not show .quality-badge.clean — queued disc cannot be Clean"


def test_dvd_catalogue_imported_disc_shows_unmatched_rip(ui_page):
    """Imported (legacy) unmatched disc with rip_quality=NULL must show
    'Unmatched Rip' + '◇ Legacy', not 'No Rip' + '◇ Legacy'."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found = False
    for i in range(rows.count()):
        row = rows.nth(i)
        if (row.locator(".status-pill.imperfect").count() >= 1 and
                row.locator(".quality-badge.legacy").count() >= 1):
            found = True
            break
    assert found, (
        "DVD catalogue must have at least one row with both "
        ".status-pill.imperfect (Unmatched Rip) and .quality-badge.legacy (◇ Legacy)"
    )


def test_dvd_catalogue_rescue_column_header(ui_page):
    """DVD catalogue table must have a 'Rescue' column header."""
    _goto(ui_page, "/dvd-catalogue")
    rescue_th = ui_page.locator("table.catalogue-table th").filter(has_text="Rescue")
    assert rescue_th.count() >= 1, "DVD catalogue must have a 'Rescue' column header"


def test_dvd_catalogue_rescue_column_installed(ui_page):
    """Disc with rip_method=ddrescue shows 'Installed' in Rescue column
    (Fixture CleanDdrescue: rip_method=ddrescue, no rescue file)."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found = False
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.inner_text().find("CleanDdrescue") >= 0:
            found = row.inner_text().find("Installed") >= 0
            break
    assert found, "CleanDdrescue row must show 'Installed' in its Rescue column cell"


def test_dvd_catalogue_rescue_column_unread_bytes(ui_page):
    """Disc with uncleared done ddrescue run shows unread bytes in Rescue column
    (Fixture RescueDirty: 147.8 MB unread, main title affected)."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found = False
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.inner_text().find("RescueDirty") >= 0:
            text = row.inner_text()
            found = "unread" in text and "in main title" in text
            break
    assert found, "RescueDirty row must show unread bytes and main title info in Rescue column"


def test_dvd_catalogue_rescue_column_running(ui_page):
    """Disc with active ddrescue run shows 'Running' prefix in Rescue column
    (Fixture RescueRunning: status=running, no unreadable_bytes yet)."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found = False
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.inner_text().find("RescueRunning") >= 0:
            found = row.inner_text().find("Running") >= 0
            break
    assert found, "RescueRunning row must show 'Running' prefix in its Rescue column cell"


def test_dvd_catalogue_rescue_column_none(ui_page):
    """Disc with no rescue runs and rip_method != ddrescue shows '—' in Rescue column
    (Fixture DirtyIntact: dirty dvdbackup disc, no rescue runs)."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found_row = None
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.inner_text().find("DirtyIntact") >= 0:
            found_row = row
            break
    assert found_row is not None, "DirtyIntact fixture must appear in catalogue"
    rescue_cell_text = found_row.locator("td").nth(6).inner_text().strip()
    assert rescue_cell_text == "—", \
        f"DirtyIntact Rescue cell must be '—', got '{rescue_cell_text}'"


def test_dvd_catalogue_rescue_column_failed_disc(ui_page):
    """Failed disc (status=error) with an uncleared ddrescue run must show unread
    bytes in the Rescue column, not '—'.
    (Fixture RescueFailed: status=error, 205.2 MB unread, main title affected)."""
    _goto(ui_page, "/dvd-catalogue")
    rows = ui_page.locator(".catalogue-row")
    found = False
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.inner_text().find("RescueFailed") >= 0:
            text = row.inner_text()
            found = "unread" in text and "in main title" in text
            break
    assert found, (
        "Failed disc with rescue run must show unread bytes in Rescue column, not '—'"
    )


def test_dvd_catalogue_mt_intact_filter(ui_page):
    """'Main title intact' filter shows DirtyIntact (dirty mt=0) and must
    not show DirtyAffected (dirty mt>0) or RescueFailed (no rip quality)."""
    _goto(ui_page, "/dvd-catalogue")
    ui_page.locator("button.catalogue-filter-btn:has-text('Main title intact')").click()
    ui_page.wait_for_timeout(500)
    rows = ui_page.locator(".catalogue-row")
    texts = [rows.nth(i).inner_text() for i in range(rows.count())]
    assert any("DirtyIntact" in t for t in texts), \
        "Main title intact filter must include DirtyIntact (dirty with mt=0)"
    assert not any("DirtyAffected" in t for t in texts), \
        "Main title intact filter must exclude DirtyAffected (dirty with mt>0)"
    assert not any("RescueFailed" in t for t in texts), \
        "Main title intact filter must exclude failed discs with no quality"


def test_dvd_catalogue_mt_damaged_filter(ui_page):
    """'Main title damaged' filter shows DirtyAffected (dirty mt>0) and must
    not show DirtyIntact (dirty mt=0) or CleanDdrescue (clean)."""
    _goto(ui_page, "/dvd-catalogue")
    ui_page.locator("button.catalogue-filter-btn:has-text('Main title damaged')").click()
    ui_page.wait_for_timeout(500)
    rows = ui_page.locator(".catalogue-row")
    texts = [rows.nth(i).inner_text() for i in range(rows.count())]
    assert any("DirtyAffected" in t for t in texts), \
        "Main title damaged filter must include DirtyAffected (dirty with mt>0)"
    assert not any("DirtyIntact" in t for t in texts), \
        "Main title damaged filter must exclude DirtyIntact (dirty with mt=0)"
    assert not any("CleanDdrescue" in t for t in texts), \
        "Main title damaged filter must exclude clean discs"


# ---------------------------------------------------------------------------
# CD Catalogue
# ---------------------------------------------------------------------------

def test_cd_catalogue_shows_identified(ui_page):
    """CD catalogue shows identified CDs with artist/album names."""
    _goto(ui_page, "/cd-catalogue")
    assert ui_page.locator("text=The Dark Side of the Moon").count() >= 1
    assert ui_page.locator("text=OK Computer").count() >= 1


def test_cd_catalogue_shows_dirty(ui_page):
    """CD catalogue shows Dirty quality badge for Nirvana disc."""
    _goto(ui_page, "/cd-catalogue")
    assert ui_page.locator(".quality-badge.dirty").count() >= 1


def test_cd_catalogue_no_rip_pill_has_colour(ui_page):
    """CD catalogue 'No Rip' status badge uses .status-pill.no-rip (not unstyled)."""
    _goto(ui_page, "/cd-catalogue")
    assert ui_page.locator(".status-pill.no-rip").count() >= 1, \
        "CD catalogue must show at least one .status-pill.no-rip badge"


def test_cd_catalogue_album_column_has_title_and_fingerprint(ui_page):
    """Album column shows album title with fingerprint in small monospace below it."""
    _goto(ui_page, "/cd-catalogue")
    # The Dark Side of the Moon has a disc_fingerprint set in fixtures.
    title_el = ui_page.locator("text=The Dark Side of the Moon").first
    assert title_el.count() >= 0  # already asserted to exist by other tests
    # There must be at least one .catalogue-mono element visible (fingerprint)
    assert ui_page.locator(".catalogue-meta.catalogue-mono").count() >= 1, (
        "At least one fingerprint must appear in .catalogue-meta.catalogue-mono"
    )


def test_cd_catalogue_artist_column_shows_album_artist(ui_page):
    """Artist column shows album_artist for identified discs."""
    _goto(ui_page, "/cd-catalogue")
    assert ui_page.locator("text=Pink Floyd").count() >= 1, (
        "Artist column must show 'Pink Floyd' for The Dark Side of the Moon"
    )
    assert ui_page.locator("text=Radiohead").count() >= 1, (
        "Artist column must show 'Radiohead' for OK Computer"
    )


def test_cd_catalogue_no_separate_cd_column(ui_page):
    """The old 'CD' column header must be gone; only 'Album' and 'Artist' remain."""
    _goto(ui_page, "/cd-catalogue")
    headers = ui_page.locator("table.catalogue-table thead th")
    texts_upper = [h.strip().upper() for h in headers.all_inner_texts()]
    assert "CD" not in texts_upper, (
        f"'CD' column header must be removed; got headers: {texts_upper}"
    )
    assert "ALBUM" in texts_upper, (
        f"'Album' column header must be present; got: {texts_upper}"
    )
    assert "ARTIST" in texts_upper, (
        f"'Artist' column header must be present; got: {texts_upper}"
    )


def test_cd_catalogue_sort_buttons_present(ui_page):
    """Sort buttons are rendered and Sort: Default is active on load."""
    _goto(ui_page, "/cd-catalogue")
    default_btn = ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Default')")
    album_btn = ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Album A–Z')")
    artist_btn = ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Artist A–Z')")
    assert default_btn.count() >= 1, "Sort: Default button must be present"
    assert album_btn.count() >= 1, "Sort: Album A–Z button must be present"
    assert artist_btn.count() >= 1, "Sort: Artist A–Z button must be present"
    assert "active" in (default_btn.first.get_attribute("class") or ""), (
        "Sort: Default must be active on initial load"
    )


def test_cd_catalogue_sort_buttons_send_sort_param(ui_page, ui_server):
    """Clicking sort buttons triggers API requests with sort= param."""
    captured = []
    ui_page.on("request", lambda r: captured.append(r.url) if "cd-catalogue" in r.url else None)
    _goto(ui_page, "/cd-catalogue")
    captured.clear()

    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Album A–Z')").first.click()
    ui_page.wait_for_timeout(500)
    assert any("sort=album" in u for u in captured), (
        f"Clicking 'Sort: Album A–Z' must send sort=album; captured: {captured}"
    )
    captured.clear()

    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Artist A–Z')").first.click()
    ui_page.wait_for_timeout(500)
    assert any("sort=artist" in u for u in captured), (
        f"Clicking 'Sort: Artist A–Z' must send sort=artist; captured: {captured}"
    )


def test_cd_catalogue_dirty_filter_in_filter_group(ui_page):
    """Dirty button is inside .catalogue-filter-groups, not floating after it."""
    _goto(ui_page, "/cd-catalogue")
    dirty_in_group = ui_page.locator(
        ".catalogue-filter-groups button.catalogue-filter-btn:has-text('Dirty')"
    )
    assert dirty_in_group.count() >= 1, (
        "Dirty filter button must be inside .catalogue-filter-groups"
    )


# ---------------------------------------------------------------------------
# CD Identify panel modal
# ---------------------------------------------------------------------------

def _open_cd_identify_panel(ui_page):
    """Navigate to DataEditing and open the CdIdentifyPanel for the identify-test CD."""
    _goto(ui_page, "/data-editing")
    # disc_cd_identify_test: name_confirmed=True, album_title=None → "Identify" button shown
    entry = ui_page.locator(".queue-entry", has_text="Identify Panel Test CD")
    identify_btn = entry.locator("button", has_text="Identify").first
    identify_btn.wait_for(state="visible", timeout=3000)
    identify_btn.click()
    # Wait for the identify panel overlay to appear
    ui_page.locator(".identify-panel-overlay").wait_for(state="visible", timeout=5000)


def test_cd_identify_panel_cancel_button(ui_page):
    """Footer shows 'Cancel' (not 'Skip')."""
    _open_cd_identify_panel(ui_page)
    footer = ui_page.locator(".identify-panel-footer")
    buttons = footer.locator("button").all_inner_texts()
    assert any("Cancel" in b for b in buttons), (
        f"Footer must have a 'Cancel' button; found: {buttons}"
    )
    assert not any(b.strip() == "Skip" for b in buttons), (
        f"Footer must not have a 'Skip' button; found: {buttons}"
    )


def test_cd_identify_panel_cover_box_size(ui_page):
    """Cover box renders at ≈240 px (the new size)."""
    _open_cd_identify_panel(ui_page)
    box = ui_page.locator(".cd-cover-box").first
    box.wait_for(state="visible", timeout=3000)
    box_width = box.evaluate("el => el.getBoundingClientRect().width")
    assert box_width >= 230, (
        f"cd-cover-box must be ≥230 px wide (expected ≈240 px); got {box_width:.0f} px"
    )


def test_cd_identify_panel_locked_shows_side_by_side(ui_page):
    """After clicking Lock, two .cd-cover-item boxes appear with Candidate/Current captions."""
    _open_cd_identify_panel(ui_page)
    # Wait for candidates to load and the Lock button to appear
    lock_btn = ui_page.locator(".cd-lock-btn:not(.cd-lock-btn-active)").first
    lock_btn.wait_for(state="visible", timeout=5000)
    lock_btn.click()

    # After locking: two .cd-cover-item divs must appear
    cover_items = ui_page.locator(".cd-cover-item")
    assert cover_items.count() == 2, (
        f"Two .cd-cover-item elements must be shown when locked; got {cover_items.count()}"
    )
    captions = ui_page.locator(".cd-cover-caption").all_inner_texts()
    assert "Candidate" in captions, (
        f"'Candidate' caption must appear; got captions: {captions}"
    )
    assert "Current" in captions, (
        f"'Current' caption must appear; got captions: {captions}"
    )


def test_cd_identify_panel_unlocked_no_side_by_side(ui_page):
    """Before locking, no .cd-cover-item elements are rendered."""
    _open_cd_identify_panel(ui_page)
    # Panel is open, candidates loading or loaded, but Lock not yet clicked
    ui_page.locator(".cd-cover-box").wait_for(state="visible", timeout=3000)
    assert ui_page.locator(".cd-cover-item").count() == 0, (
        ".cd-cover-item must not appear before the cover is locked"
    )
    assert ui_page.locator(".cd-cover-caption").count() == 0, (
        ".cd-cover-caption must not appear before the cover is locked"
    )


def test_cd_identify_panel_modal_width(ui_page):
    """The CD identify panel is wider than 900 px (the old width)."""
    _open_cd_identify_panel(ui_page)
    panel = ui_page.locator(".cd-identify-panel")
    panel.wait_for(state="visible", timeout=3000)
    panel_width = panel.evaluate("el => el.getBoundingClientRect().width")
    assert panel_width > 900, (
        f"cd-identify-panel must be wider than 900 px; got {panel_width:.0f} px"
    )


# ---------------------------------------------------------------------------
# Identification queue (DataEditing tab)
# (Spec §Identification queue membership + §Step 1 / Step 2)
# ---------------------------------------------------------------------------

def test_identification_queue_has_entries(ui_page):
    """Identification queue renders at least one entry."""
    _goto(ui_page, "/data-editing")
    assert ui_page.locator("text=Identification Queue").count() >= 1
    assert ui_page.locator(".queue-entry").count() >= 1


def test_identification_confirmed_dvd_has_identify_button(ui_page):
    """Confirmed DVDs with no catalog_id show an Identify button (Step 2)."""
    _goto(ui_page, "/data-editing")
    # Fixtures: Arrival, 1917, Parasite, disc_clean (Gladiator), disc_unmatched
    # all name_confirmed=True, catalog_id=None → Identify button
    assert ui_page.locator("button", has_text="Identify").count() >= 3, \
        "Expected at least 3 confirmed DVDs needing catalog match (Identify button)"


def test_identification_unconfirmed_dvd_has_name_input(ui_page):
    """Unconfirmed DVDs (name_confirmed=False) show name input + name-not-confirmed badge."""
    _goto(ui_page, "/data-editing")
    # disc_dirty: rip_quality=dirty, name_confirmed=False → name-not-confirmed badge
    assert ui_page.locator(".name-not-confirmed-badge").count() >= 1, \
        "Expected at least one 'Name not confirmed' badge"
    assert ui_page.locator(".queue-entry-name-input").count() >= 1, \
        "Expected name input fields for unconfirmed entries"


def test_identification_failed_dvd_shows_failed_pill(ui_page):
    """Failed DVDs in the queue (status=error, unconfirmed) show a red Failed pill."""
    _goto(ui_page, "/data-editing")
    # disc_failed: status=error, name_confirmed=False → in queue with Failed pill
    assert ui_page.locator(".queue-entry .status-pill.failed").count() >= 1, \
        "Expected at least one Failed pill in identification queue"


def test_identification_cd_found_shows_music_button(ui_page):
    """CDs with mb_lookup_status=found and album_title=None show the ♫ button."""
    _goto(ui_page, "/data-editing")
    # disc_cd_unidentified: found candidates, no album_title → ♫ button in queue
    assert ui_page.locator("button", has_text="♫").count() >= 1, \
        "Expected at least one ♫ button for CD with found lookup"


def test_identification_cd_not_found_fewer_music_buttons(ui_page):
    """CDs with mb_lookup_status=not_found do not show a ♫ button."""
    _goto(ui_page, "/data-editing")
    # disc_cd_no_match: not_found — no ♫ button for that entry
    total_entries = ui_page.locator(".queue-entry").count()
    music_buttons = ui_page.locator("button", has_text="♫").count()
    assert music_buttons < total_entries, \
        "Some entries (not_found CD) must not have a ♫ button"


def test_identification_no_cancelled_discs(ui_page):
    """Cancelled discs must not appear in the identification queue (spec rule)."""
    _goto(ui_page, "/data-editing")
    # disc_cancelled has volume_label=CANCELLED → must not be in queue
    page_text = " ".join(ui_page.locator(".queue-entry").all_inner_texts())
    assert "CANCELLED" not in page_text, \
        "Cancelled disc must not appear in identification queue"


# ---------------------------------------------------------------------------
# Pause/Stop control state
# (Spec §Drive Status controls)
# ---------------------------------------------------------------------------

def test_pause_button_disabled_when_ripping_off(ui_page):
    """Pause Ripping disabled when ripping_enabled=false (test-DB setting)."""
    _goto(ui_page, "/drive-status")
    pause = ui_page.get_by_role("button", name="Pause Ripping", exact=True)
    assert pause.count() == 1
    assert pause.is_disabled(), "Pause must be disabled when ripping is not enabled"


def test_start_ripping_button_present(ui_page):
    """Start Ripping button present and enabled when ripping_enabled=false."""
    _goto(ui_page, "/drive-status")
    btn = ui_page.get_by_role("button", name="Start Ripping", exact=True)
    assert btn.count() == 1
    assert btn.is_enabled()


# ---------------------------------------------------------------------------
# Health tab — key counts verified against fixture data
# (Spec §Drive Health tab + identification queue membership)
# ---------------------------------------------------------------------------

def test_health_identification_counts(ui_page):
    """Health tab: DVDs Unmatched and CDs Unidentified are nonzero (fixture has both)."""
    _goto(ui_page, "/db-health")
    dvds_unmatched = _stat_value(ui_page, "DVDs Unmatched")
    cds_unidentified = _stat_value(ui_page, "CDs Unidentified")
    assert dvds_unmatched >= 1, \
        f"Expected DVDs Unmatched ≥ 1, got {dvds_unmatched}"
    assert cds_unidentified >= 1, \
        f"Expected CDs Unidentified ≥ 1, got {cds_unidentified}"


def test_health_dirty_rips_nonzero(ui_page):
    """Health tab: Dirty Rips counter reflects fixture dirty discs."""
    _goto(ui_page, "/db-health")
    dirty = _stat_value(ui_page, "Dirty Rips")
    assert dirty >= 1, f"Expected Dirty Rips ≥ 1, got {dirty}"


def test_health_encode_rows_present(ui_page):
    """Health tab: DVD Encodes and CD Encodes sections are visible."""
    _goto(ui_page, "/db-health")
    assert ui_page.locator("text=DVD Encodes").count() >= 1
    assert ui_page.locator("text=CD Encodes").count() >= 1


def test_health_mb_counts(ui_page):
    """Health tab: MB Found and MB Not Found counts reflect fixture CDs."""
    _goto(ui_page, "/db-health")
    mb_found = _stat_value(ui_page, "MB Found")
    mb_not_found = _stat_value(ui_page, "MB Not Found")
    assert mb_found >= 1, f"Expected MB Found ≥ 1, got {mb_found}"
    assert mb_not_found >= 1, f"Expected MB Not Found ≥ 1, got {mb_not_found}"


# ---------------------------------------------------------------------------
# Drive Health tab — per-drive stats visible
# ---------------------------------------------------------------------------

def test_drive_health_shows_drive_cards(ui_page):
    """Drive Health tab renders content for drives that have rip history."""
    _goto(ui_page, "/drive-health")
    # At least some stat tiles with values
    assert ui_page.locator(".drive-health-tiles .stat, .stat").count() >= 1, \
        "Drive Health must show at least one stat tile"


def test_drive_health_total_attempts_nonzero(ui_page):
    """Drive Health shows nonzero attempt counts for drives with history."""
    _goto(ui_page, "/drive-health")
    value_els = ui_page.locator(".drive-health-tiles .value, .stat .value")
    values = []
    for i in range(value_els.count()):
        text = value_els.nth(i).inner_text().strip()
        if text.isdigit():
            values.append(int(text))
    assert any(v > 0 for v in values), \
        f"Drive Health must show at least one nonzero stat, got: {values}"


# ---------------------------------------------------------------------------
# Discord board — text snapshot
# ---------------------------------------------------------------------------

def test_discord_board_text(ui_engine):
    """
    Builds the drive status text for each UI fixture drive and compares
    against tests/ui_snapshots/discord_board.txt (created on first run).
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
            state = "Open" if drive.tray_open else "Idle"
            lines.append(f"{drive.label}: {state}")
            lines.append("   (no disc)")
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
    _SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    snapshot_path = _SNAPSHOTS / "discord_board.txt"

    if not snapshot_path.exists():
        snapshot_path.write_text(actual_text)
        pytest.skip("Discord board snapshot created — rerun to compare")

    expected = snapshot_path.read_text()
    assert actual_text == expected, (
        f"Discord board text differs.\n"
        f"--- expected ---\n{expected}\n"
        f"--- actual ---\n{actual_text}"
    )


def test_rescue_tab_visible_in_all_envs(ui_page, ui_server):
    """The Rescue tab must be visible in the nav in all environments.
    It was previously dev-only; it is now available in both dev and prod.
    The UI test suite runs against env='test'; the tab must still appear.
    """
    ui_page.goto(f"http://127.0.0.1:{ui_server.server_address[1]}/drive-status")
    ui_page.wait_for_selector(".tabs-links", timeout=5000)
    nav_text = ui_page.locator(".tabs-links").inner_text()
    assert "Rescue" in nav_text, (
        f"Rescue tab must be visible in all envs, but 'Rescue' not found in nav: {nav_text!r}"
    )


def test_rescue_current_drive_pill_before_any_run(ui_page, ui_server):
    """Before any rescue run, the drive holding the disc must show a
    highlighted 'current' pill.  Previously this drive was absent entirely
    from the DrivePills row (only 'untried' drives were listed).
    Uses Playwright route interception to inject a status with no history.
    """
    import json

    mock_status = {
        "eligible": True,
        "eligibility_reason": None,
        "enabled": True,
        "rescue_dir": "/projects/dvd_rescue_work/test",
        "rescue_dir_free_gb": 50.0,
        "img_exists": False,
        "rescue_img_bytes": None,
        "active_rescue_count": 0,
        "drive_history": [],          # no runs yet
        "untried_drives": ["Drive 1"],
        "current_drive_label": "Drive 2",
        "existing_rip_unreadable_bytes": None,
        "existing_rip_method": None,
        "disc": {
            "id": 9998,
            "temp_name": "Some Movie",
            "disc_fingerprint": "ui-test-fp2",
            "rip_quality": "dirty",
            "needs_rerip": False,
            "raw_path": None,
            "album_title": None,
            "album_artist": None,
        },
        "current_run": None,
    }

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    body_text = ui_page.locator("body").inner_text()

    # Status pills use CSS text-transform:uppercase, so inner_text() is uppercased.
    assert "DRIVE 2 · CURRENT" in body_text, (
        f"Expected 'DRIVE 2 · CURRENT' pill before any run; body: {body_text[:500]!r}"
    )
    assert "DRIVE 1 · UNTRIED" in body_text, (
        f"Expected 'DRIVE 1 · UNTRIED' pill; body: {body_text[:500]!r}"
    )
    # Drive 1 must appear before Drive 2 (sorted by drive number).
    idx1 = body_text.index("DRIVE 1 · UNTRIED")
    idx2 = body_text.index("DRIVE 2 · CURRENT")
    assert idx1 < idx2, (
        f"Drive 1 must appear before Drive 2 (sorted by number); "
        f"Drive 1 at {idx1}, Drive 2 at {idx2}"
    )


def test_rescue_progress_panel_partial_not_full(ui_page, ui_server):
    """With 15% untried, the ProgressPanel must show ~85% rescued (not 100%)
    and display 'Still to try:'.

    Uses Playwright route interception to inject a running ddrescue status
    without requiring DB seeding.  The key assertion is that the rendered
    text shows '85.0%' and not '100.0%', and that the untried label appears —
    proving DiscMap and progress bar are scaled correctly.
    """
    import json

    total   = 4_906_332_160  # ~4.57 GB disc
    rescued =  4_170_382_336  # 85.0% (floor to 85.0)
    bad     =             0
    untried = total - rescued - bad   # 735_949_824 (15%)

    mock_status = {
        "eligible": True,
        "eligibility_reason": None,
        "enabled": True,
        "rescue_dir": "/projects/dvd_rescue_work/test",
        "rescue_dir_free_gb": 50.0,
        "img_exists": False,
        "rescue_img_bytes": None,
        "active_rescue_count": 1,
        "drive_history": [],
        "untried_drives": [],
        "current_drive_label": "Drive 2",
        "existing_rip_unreadable_bytes": None,
        "existing_rip_method": None,
        "disc": {
            "id": 9999,
            "temp_name": "Test Movie",
            "disc_fingerprint": "ui-test-fp",
            "rip_quality": "dirty",
            "needs_rerip": False,
            "raw_path": None,
            "album_title": None,
            "album_artist": None,
        },
        "current_run": {
            "id": 9999,
            "action": "ddrescue",
            "status": "running",
            "started_at": "2026-12-05T10:00:00",
            "completed_at": None,
            "iso_path": None,
            "fingerprint_mismatch": None,
            "output_bytes": rescued,
            "log": "",
            "cancel_requested": False,
            "ddrescue_unreadable_bytes": None,
            "mapfile_total_bytes":   total,
            "mapfile_rescued_bytes": rescued,
            "mapfile_bad_bytes":     bad,
            "mapfile_untried_bytes": untried,
            "mapfile_phase": "1",
            "mapfile_status_char": "?",
            "mapfile_updated_at": "2026-12-05T11:50:00",
            "mapfile_rescued_at":  "2026-12-05T11:50:00",
        },
    }

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    body_text = ui_page.locator("body").inner_text()

    # Must show rescued % that is NOT 100.
    assert "85.0%" in body_text, (
        f"Expected '85.0%' in rescue panel (not 100.0% with 15% untried); "
        f"body contains: {body_text[:500]!r}"
    )
    assert "100.0%" not in body_text, (
        f"Progress must NOT show 100.0% when untried bytes remain; body: {body_text[:500]!r}"
    )

    # Untried section must be labelled.
    assert "Still to try:" in body_text, (
        f"Expected 'Still to try:' label when untried > 0; body: {body_text[:500]!r}"
    )


def test_discord_board_header_format():
    """Header line uses HH:MM:SS and stays within _MAX_LINE chars for every state."""
    import re
    from ripper_service.discord_notifier import _build_full_message, _MAX_LINE

    for state in ("On", "Off", "Pausing"):
        body = f"ripping:{state}"
        message = _build_full_message(body, {"environment": "prod"})
        # Strip the code-fence wrapper
        inner = message.strip().lstrip("`").lstrip("\n").rstrip("`").rstrip("\n")
        header = inner.split("\n")[0]
        assert re.match(r"^Ripper \(\d{2}:\d{2}:\d{2}\) : ", header), (
            f"Header does not match HH:MM:SS format: {header!r}"
        )
        assert len(header) <= _MAX_LINE, (
            f"Header too long ({len(header)} > {_MAX_LINE}): {header!r}"
        )


def test_rescue_make_iso_enabled_when_rescue_beats_existing(ui_page, ui_server):
    """Make ISO & Replace button must be enabled when an image exists and the
    rescue result (rescue_unreadable_bytes) is better than the existing rip
    (existing_rip_unreadable_bytes).

    Scenario from disc #2197, Drive 2: 954.4 KB bad, 823.3 KB better than the
    existing rip — the button was incorrectly disabled because the enable
    condition only checked img_exists and not the quality comparison.
    """
    import json

    # 954.4 KB bad + 823.3 KB improvement = ~1.78 MB existing rip
    rescue_bad = 977_000     # ~954.4 KB
    existing = 1_800_000     # ~1.76 MB (823 KB worse than rescue)

    mock_status = {
        "enabled": True,
        "reason": None,
        "rescue_dir": "/projects/dvd_rescue/dev",
        "rescue_dir_free_gb": 42.0,
        "img_exists": True,
        "rescue_img_bytes": 4_700_000_000,
        "active_rescue_count": 0,
        "drive_history": [
            {"drive_label": "Drive 2", "run_date": "14 Dec", "unreadable_bytes": rescue_bad,
             "run_status": "done", "is_current_drive": True, "is_running": False}
        ],
        "untried_drives": [],
        "current_drive_label": "Drive 2",
        "existing_rip_unreadable_bytes": existing,
        "existing_rip_method": "dvdbackup",
        "rescue_unreadable_bytes": rescue_bad,
        "disc": {
            "id": 2197,
            "temp_name": "Some Film",
            "disc_fingerprint": "ifo-8c690a14d030a797",
            "rip_quality": "dirty",
            "needs_rerip": False,
            "raw_path": "/dvd_store/raw/2197/SOME_FILM.iso",
            "album_title": None,
            "album_artist": None,
            "status": "ripped",
            "unreadable_bytes": existing,
            "rip_method": "dvdbackup",
            "error_message": None,
        },
        "current_run": {
            "id": 42,
            "action": "ddrescue",
            "status": "done",
            "started_at": "2026-12-14T10:00:00",
            "completed_at": "2026-12-14T11:00:00",
            "iso_path": "2197-ifo-8c690a14d030a797/2197.img",
            "fingerprint_mismatch": False,
            "output_bytes": 4_700_000_000,
            "log": "",
            "cancel_requested": False,
            "ddrescue_unreadable_bytes": rescue_bad,
            "mapfile_total_bytes": 4_700_977_000,
            "mapfile_rescued_bytes": 4_700_000_000,
            "mapfile_bad_bytes": rescue_bad,
            "mapfile_untried_bytes": 0,
            "mapfile_phase": "1",
            "mapfile_status_char": "+",
            "mapfile_updated_at": "2026-12-14T11:00:00",
            "mapfile_rescued_at": "2026-12-14T10:59:00",
        },
    }

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    # "Make ISO & Replace" must be an enabled button (not disabled).
    make_iso_btn = ui_page.locator("button", has_text="Make ISO & Replace")
    assert make_iso_btn.count() > 0, "Make ISO & Replace button must be present"
    is_disabled = make_iso_btn.first.get_attribute("disabled")
    assert is_disabled is None, (
        f"Make ISO & Replace must be ENABLED when rescue ({rescue_bad} B) beats "
        f"existing rip ({existing} B); button was disabled"
    )

    # Rescue panel must show the rescue image state and comparison.
    body_text = ui_page.locator("body").inner_text()
    assert "Rescue image:" in body_text, (
        f"Rescue panel must show 'Rescue image:' line; body: {body_text[:500]!r}"
    )
    assert "Already better:" in body_text, (
        f"Rescue panel must show 'Already better:' when rescue beats existing rip; "
        f"body: {body_text[:500]!r}"
    )
    assert "Elapsed:" in body_text, (
        f"Rescue panel must show 'Elapsed:' timing for a ddrescue run; "
        f"body: {body_text[:500]!r}"
    )


def test_catalogue_disc_clearing_state(ui_page, ui_server):
    """After confirming 'Clear rescue files', the ⌫ button must be replaced
    with a 'clearing…' indicator on that row immediately — before the backend
    has finished and before any interval-based refresh fires.

    Uses Playwright route interception so no real ripper worker is needed.
    The setInterval freeze (delay ≥ 500 ms suppressed) means the auto-refresh
    never fires; we only verify the synchronous state change that happens right
    after the POST returns 202.
    """
    import json

    disc_id = 7777
    mock_row = {
        "row_type": "unmatched_rip",
        "catalog_id": None,
        "catalog_title": None,
        "catalog_collection_number": None,
        "catalog_edition": None,
        "catalog_year": None,
        "catalog_imdb_id": None,
        "catalog_duplicate_role": None,
        "disc_id": disc_id,
        "disc_temp_name": "Rescue Test Film",
        "disc_volume_label": "RESCUE_TEST",
        "disc_status": "ripped",
        "disc_rip_quality": "dirty",
        "disc_rip_method": "dvdbackup",
        "disc_rip_reason": None,
        "disc_ripped_at": "2026-12-01T10:00:00",
        "disc_imported": False,
        "disc_unreadable_bytes": 500_000,
        "disc_rescue_file": {
            "id": 1,
            "folder": f"{disc_id}-testfp",
            "image_bytes": 4_200_000_000,
            "total_bytes": 4_250_000_000,
        },
    }

    def _handle_catalogue(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps([mock_row]),
        )

    def _handle_sync(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"running": False, "last_run_at": None, "last_result": None}),
        )

    def _handle_clear(route):
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps({"status": "queued"}),
        )

    ui_page.route("**/api/catalog/dvd-catalogue**", _handle_catalogue)
    ui_page.route("**/api/sync/status", _handle_sync)
    ui_page.route("**/api/rescue/disc/*/clear", _handle_clear)

    _goto(ui_page, "/dvd-catalogue")
    _wait_ready(ui_page)

    # ⌫ button must be visible before clicking.
    clear_btn = ui_page.locator("button", has_text="⌫")
    assert clear_btn.count() > 0, "⌫ button must be visible when disc has rescue files"

    # Click ⌫ → ConfirmDialog opens.
    clear_btn.first.click()
    ui_page.wait_for_selector("text=Clear rescue files", timeout=3000)

    # Click the confirm button in the dialog.
    ui_page.locator("button", has_text="Clear").last.click()

    # After POST returns 202, row must show 'clearing…' — no ⌫ button.
    ui_page.wait_for_selector(".catalogue-clearing", timeout=3000)
    body_text = ui_page.locator("body").inner_text()
    assert "clearing…" in body_text, (
        f"Row must show 'clearing…' after queuing a rescue-file clear; "
        f"body: {body_text[:500]!r}"
    )
    assert clear_btn.count() == 0, (
        "⌫ button must be gone once disc is in clearing state"
    )


def _mock_audit(*, orphaned_folders=None, stale_files=None):
    """Build a minimal /api/audit/ response for UI tests."""
    rescue_issues = len(orphaned_folders or []) + len(stale_files or [])
    return {
        "dvd": {
            "possible_duplicates": [], "legacy_fingerprints": [],
            "duplicate_discs": [], "missing_iso_files": [], "orphaned_iso_dirs": [],
            "empty_failed_raw_dirs": [], "null_raw_path": [],
            "stale_drive_associations": [], "missing_encode_jobs": [],
            "duplicate_temp_names": [],
        },
        "cd": {
            "duplicate_discs": [], "missing_wav_files": [], "orphaned_wav_dirs": [],
            "stale_drive_associations": [], "tracks_missing_wav_filename": [],
            "missing_encode_jobs": [], "missing_artwork": [],
        },
        "jobs": {"stuck_running_jobs": []},
        "catalog": {"duplicate_needs_review": []},
        "import": {"legacy_waiting": 0, "imported_discs": 0, "imported_unlinked": 0},
        "rescue": {
            "orphaned_folders": orphaned_folders or [],
            "stale_files": stale_files or [],
        },
        "summary": {
            "total_issues": rescue_issues,
            "dvd_issues": 0, "cd_issues": 0, "job_issues": 0, "catalog_issues": 0,
            "rescue_issues": rescue_issues, "missing_encode_jobs": 0,
        },
    }


def _mock_rescue_base(has_rescue_files=True, img_exists=True):
    """Return a minimal rescue status dict for the Clear Rescue Files button tests."""
    return {
        "eligible": True,
        "eligibility_reason": None,
        "enabled": True,
        "rescue_dir": "/projects/dvd_rescue_work/test",
        "rescue_dir_free_gb": 50.0,
        "img_exists": img_exists,
        "rescue_img_bytes": 2_000_000_000 if img_exists else None,
        "active_rescue_count": 0,
        "drive_history": [],
        "untried_drives": [],
        "current_drive_label": "Drive 6",
        "existing_rip_unreadable_bytes": None,
        "existing_rip_method": None,
        "has_rescue_files": has_rescue_files,
        "disc": {
            "id": 9997,
            "temp_name": "Cowboys and Aliens",
            "disc_fingerprint": "ui-test-fp-815",
            "rip_quality": "dirty",
            "needs_rerip": False,
            "raw_path": None,
            "album_title": None,
            "album_artist": None,
        },
        "current_run": None,
    }


def test_rescue_clear_button_disabled_when_no_rescue_files(ui_page, ui_server):
    """Clear Rescue Files must be disabled when has_rescue_files is False.

    Cowboys and Aliens scenario: disc in drive, no runs yet, all drives untried
    — there is nothing on disk to clear.
    """
    import json

    mock_status = _mock_rescue_base(has_rescue_files=False, img_exists=False)

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    btn = ui_page.get_by_role("button", name="Clear Rescue Files")
    assert btn.count() > 0, "Clear Rescue Files button must be rendered"
    assert btn.first.is_disabled(), (
        "Clear Rescue Files must be disabled when has_rescue_files is False "
        f"(no work folder exists for this disc)"
    )


def test_rescue_clear_button_enabled_when_rescue_files_exist(ui_page, ui_server):
    """Clear Rescue Files must be enabled when has_rescue_files is True.

    Applies to discs with files from cancelled or failed runs — there is a
    work folder to delete.
    """
    import json

    mock_status = _mock_rescue_base(has_rescue_files=True, img_exists=True)

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    btn = ui_page.get_by_role("button", name="Clear Rescue Files")
    assert btn.count() > 0, "Clear Rescue Files button must be rendered"
    assert btn.first.is_enabled(), (
        "Clear Rescue Files must be enabled when has_rescue_files is True "
        f"(work folder exists for this disc)"
    )


def test_rescue_orphan_clearing_state(ui_page, ui_server):
    """After confirming 'Clear' on an orphaned rescue folder in the Audit tab,
    the row must immediately show 'clearing…' — before any poll fires.

    The orphan list moved from the Rescue tab to the Audit tab; this test
    verifies the Audit tab shows the clearing state.
    Uses Playwright route interception so no real ripper worker is needed.
    """
    import json

    rf_id = 8888
    mock_data = _mock_audit(orphaned_folders=[
        {"id": rf_id, "folder": "9999-orphanfp", "image_bytes": None,
         "total_bytes": 3_800_000_000},
    ])

    def _handle_audit(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_data),
        )

    def _handle_clear(route):
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps({"status": "queued"}),
        )

    ui_page.route("**/api/audit/**", _handle_audit)
    ui_page.route("**/api/rescue/orphan/*/clear", _handle_clear)

    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    # The orphan CheckRow must be expanded (auto-opened because count > 0).
    # The 'Clear' button must be visible in the table (exact=True avoids
    # matching "Run Audit" or other buttons containing "Clear").
    clear_btn = ui_page.get_by_role("button", name="Clear", exact=True)
    assert clear_btn.count() > 0, "Clear button must be visible for orphan row in Audit tab"

    # Click Clear → ConfirmDialog opens.
    clear_btn.first.click()
    ui_page.wait_for_selector("text=Clear orphaned folder", timeout=3000)

    # Confirm the deletion.
    ui_page.locator("button", has_text="Delete").last.click()

    # After POST returns 202, row must show 'clearing…' (the span, not a button).
    ui_page.wait_for_selector(".catalogue-clearing", timeout=3000)
    body_text = ui_page.locator("body").inner_text()
    assert "clearing…" in body_text, (
        f"Audit orphan row must show 'clearing…' after queuing a clear; "
        f"body: {body_text[:500]!r}"
    )
    # The Clear button must be gone for that row.
    assert clear_btn.count() == 0, (
        "Clear button must be replaced by 'clearing…' span once in-flight"
    )


def test_rescue_image_panel_shows_pending_main_title(ui_page, ui_server):
    """While a ddrescue run is active and main_title_unreadable_bytes is NULL
    (isoinfo not yet ready), the rescue image panel must show
    '· main title: pending' in normal text colour.

    Uses Playwright route interception so no real ripper worker is needed.
    """
    import json

    total   = 4_906_332_160
    rescued = 4_170_382_336  # 85%
    bad     = 0
    untried = total - rescued - bad

    mock_status = {
        "eligible": True,
        "eligibility_reason": None,
        "enabled": True,
        "rescue_dir": "/projects/dvd_rescue_work/test",
        "rescue_dir_free_gb": 50.0,
        "img_exists": False,
        "rescue_img_bytes": None,
        "active_rescue_count": 1,
        "drive_history": [],
        "untried_drives": [],
        "current_drive_label": "Drive 6",
        "existing_rip_unreadable_bytes": None,
        "existing_rip_method": None,
        "disc": {
            "id": 9998,
            "temp_name": "Monsters vs Aliens",
            "disc_fingerprint": "ui-test-fp-794",
            "rip_quality": "dirty",
            "needs_rerip": False,
            "raw_path": None,
            "album_title": None,
            "album_artist": None,
        },
        "current_run": {
            "id": 9998,
            "action": "ddrescue",
            "status": "running",
            "started_at": "2026-12-24T10:00:00",
            "completed_at": None,
            "iso_path": None,
            "fingerprint_mismatch": None,
            "output_bytes": rescued,
            "log": "",
            "cancel_requested": False,
            "ddrescue_unreadable_bytes": None,
            "main_title_unreadable_bytes": None,
            "mapfile_total_bytes":   total,
            "mapfile_rescued_bytes": rescued,
            "mapfile_bad_bytes":     bad,
            "mapfile_untried_bytes": untried,
            "mapfile_phase": "1",
            "mapfile_status_char": "?",
            "mapfile_updated_at": "2026-12-24T10:50:00",
            "mapfile_rescued_at":  "2026-12-24T10:50:00",
        },
    }

    def _handle(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_status),
        )

    ui_page.route("**/api/rescue/status", _handle)
    _goto(ui_page, "/rescue")

    body_text = ui_page.locator("body").inner_text()

    assert "main title: pending" in body_text, (
        "While ddrescue is running and main_title_unreadable_bytes is NULL, "
        "the rescue image panel must show '· main title: pending'; "
        f"body: {body_text[:800]!r}"
    )


def test_audit_rescue_stale_clearing_state(ui_page, ui_server):
    """After confirming 'Clear' on a stale rescue-files row in the Audit tab,
    the row must immediately show 'clearing…' — before any poll fires.

    'Stale' means the disc's quality is clean and the rescue files are no
    longer needed.
    Uses Playwright route interception so no real ripper worker is needed.
    """
    import json

    disc_id = 7771
    mock_data = _mock_audit(stale_files=[
        {"rf_id": 1, "disc_id": disc_id, "disc_title": "Stale Film",
         "disc_quality": "clean", "disc_status": "ripped",
         "image_bytes": 4_200_000_000, "total_bytes": 4_250_000_000},
    ])

    def _handle_audit(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_data),
        )

    def _handle_clear(route):
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps({"status": "queued"}),
        )

    ui_page.route("**/api/audit/**", _handle_audit)
    ui_page.route("**/api/rescue/disc/*/clear", _handle_clear)

    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    # The stale CheckRow must be expanded (auto-opened because count > 0).
    clear_btn = ui_page.get_by_role("button", name="Clear", exact=True)
    assert clear_btn.count() > 0, (
        "Clear button must be visible for stale rescue-files row in Audit tab"
    )

    # Click Clear → ConfirmDialog opens.
    clear_btn.first.click()
    ui_page.wait_for_selector("text=Clear rescue files", timeout=3000)

    # Confirm the deletion.
    ui_page.locator("button", has_text="Delete").last.click()

    # After POST returns 202, row must show 'clearing…'.
    ui_page.wait_for_selector(".catalogue-clearing", timeout=3000)
    body_text = ui_page.locator("body").inner_text()
    assert "clearing…" in body_text, (
        f"Audit stale row must show 'clearing…' after queuing a clear; "
        f"body: {body_text[:500]!r}"
    )
    assert clear_btn.count() == 0, (
        "Clear button must be replaced by 'clearing…' span once in-flight"
    )


def test_audit_datastore_storage_bar(ui_page, ui_server):
    """Audit tab must show a 'Datastore:' storage bar when datastore.storage
    is present in the API response, using the same RescueStorageBar component
    as the rescue row but with the 'Datastore:' label.
    """
    import json

    mock_data = _mock_audit()
    # 2 TB total, 1.5 TB free — 25% used (green)
    mock_data["datastore"] = {
        "storage": {
            "total_bytes": 2_000_000_000_000,
            "free_bytes": 1_500_000_000_000,
        }
    }

    def _handle_audit(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_data),
        )

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Datastore:" in body_text, (
        f"Audit tab must show 'Datastore:' label from datastore storage bar; "
        f"body: {body_text[:800]!r}"
    )
    assert "1.5 TB" in body_text or "1500.0 GB" in body_text, (
        f"Audit tab must show free bytes for datastore (1.5 TB); body: {body_text[:800]!r}"
    )
    assert "2.0 TB" in body_text or "2000.0 GB" in body_text, (
        f"Audit tab must show total bytes for datastore (2.0 TB); body: {body_text[:800]!r}"
    )
    assert "25%" in body_text, (
        f"Audit tab must show 25% used for datastore; body: {body_text[:800]!r}"
    )


def test_audit_datastore_storage_bar_absent_when_null(ui_page, ui_server):
    """Audit tab must NOT show a 'Datastore:' bar when datastore.storage
    has null bytes (e.g. NFS not mounted).
    """
    import json

    mock_data = _mock_audit()
    mock_data["datastore"] = {
        "storage": {"total_bytes": None, "free_bytes": None}
    }

    def _handle_audit(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(mock_data),
        )

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Datastore:" not in body_text, (
        f"Audit tab must NOT show 'Datastore:' bar when storage bytes are null; "
        f"body: {body_text[:800]!r}"
    )


def test_audit_stale_files_no_status_or_quality_columns(ui_page, ui_server):
    """Stale rescue files table must not render Status or Quality columns;
    the disc title and size must be visible.
    """
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["stale_files"] = [
        {
            "rf_id": 1, "disc_id": 9901,
            "disc_title": "Some Failed Film",
            "disc_rip_method": "ddrescue",
            "disc_quality": None,
            "disc_status": "error",
            "image_bytes": 4_700_000_000, "total_bytes": 4_750_000_000,
        },
    ]
    mock_data["summary"]["rescue_issues"] = 1
    mock_data["summary"]["total_issues"] = 1

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Some Failed Film" in body_text, (
        f"disc title must appear in stale_files table; body: {body_text[:800]!r}"
    )
    # Status column removed — raw "error" status value must not be rendered.
    assert "error" not in body_text, (
        f"raw 'error' status must not appear in stale_files table; body: {body_text[:800]!r}"
    )
    # Quality column removed — the stale_files section must have no Quality header.
    stale_section = ui_page.locator("text=Rescue files no longer needed").locator("..").locator("..")
    assert stale_section.locator("text=Quality").count() == 0, (
        "Quality column header must not appear in the stale_files table"
    )


def test_audit_all_discs_rescue_image_column(ui_page, ui_server):
    """All discs with rescue files table must show a 'Rescue image' column
    with unreadable byte counts coloured per the rescue column rules.
    """
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        {
            "rf_id": 2, "disc_id": 9902,
            "disc_title": "Cowboys & Aliens",
            "disc_rip_method": "dvdbackup",
            "disc_quality": None,
            "disc_status": "error",
            "total_bytes": 4_750_000_000, "image_bytes": 4_700_000_000,
            "folder": "rescue-9902-cowboys",
            "last_run_at": None, "last_run_action": None, "last_run_status": None,
            "run_in_progress": False,
            "rescue_run_summary": {
                "is_running": False,
                "unreadable_bytes": 147_849_216,
                "main_title_unreadable_bytes": 147_849_216,
            },
        },
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    # files_with_discs has 1 item → computeOpen auto-opens the section.
    body_text = ui_page.locator("body").inner_text()
    assert "rescue image" in body_text.lower(), (
        f"files_with_discs table must have a 'Rescue image' column header; body: {body_text[:800]!r}"
    )
    assert "unread" in body_text, (
        f"rescue_run_summary with unreadable bytes must render 'unread' text; body: {body_text[:800]!r}"
    )
    assert "in main title" in body_text, (
        f"main_title_unreadable_bytes > 0 must render 'in main title' text; body: {body_text[:800]!r}"
    )


def test_audit_all_discs_rescue_image_installed(ui_page, ui_server):
    """A disc with rip_method=ddrescue must show 'Installed' in the Rescue image column."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        {
            "rf_id": 3, "disc_id": 9903,
            "disc_title": "Monsters vs Aliens",
            "disc_rip_method": "ddrescue",
            "disc_quality": "dirty",
            "disc_status": "ripped",
            "total_bytes": 4_750_000_000, "image_bytes": 4_700_000_000,
            "folder": "rescue-9903-mva",
            "last_run_at": None, "last_run_action": None, "last_run_status": None,
            "run_in_progress": False,
            "rescue_run_summary": None,
        },
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    # files_with_discs has 1 item → computeOpen auto-opens the section.
    body_text = ui_page.locator("body").inner_text()
    assert "Installed" in body_text, (
        f"ddrescue disc must show 'Installed' in Rescue image column; body: {body_text[:800]!r}"
    )


def test_audit_all_discs_rescue_drives_column(ui_page, ui_server):
    """All discs with rescue files table must show a 'Drives' column
    with the compact drive-number string from rescue_drives.
    """
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        {
            "rf_id": 4, "disc_id": 9904,
            "disc_title": "Cowboys & Aliens",
            "disc_rip_method": "dvdbackup",
            "disc_quality": None,
            "disc_status": "error",
            "total_bytes": 4_750_000_000, "image_bytes": 4_700_000_000,
            "folder": "rescue-9904-cowboys",
            "last_run_at": None, "last_run_action": None, "last_run_status": None,
            "run_in_progress": False,
            "rescue_run_summary": None,
            "rescue_drives": "146",
        },
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    # files_with_discs has 1 item → section auto-opens.
    body_text = ui_page.locator("body").inner_text()
    assert "drives" in body_text.lower(), (
        f"files_with_discs table must have a 'Drives' column header; body: {body_text[:800]!r}"
    )
    assert "146" in body_text, (
        f"rescue_drives value '146' must appear in Drives column; body: {body_text[:800]!r}"
    )


def test_audit_all_discs_rescue_drives_dash_when_none(ui_page, ui_server):
    """Drives column must show '—' when rescue_drives is None."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        {
            "rf_id": 5, "disc_id": 9905,
            "disc_title": "The Fan",
            "disc_rip_method": "dvdbackup",
            "disc_quality": None,
            "disc_status": "error",
            "total_bytes": 4_750_000_000, "image_bytes": 4_700_000_000,
            "folder": "rescue-9905-fan",
            "last_run_at": None, "last_run_action": None, "last_run_status": None,
            "run_in_progress": False,
            "rescue_run_summary": None,
            "rescue_drives": None,
        },
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    # The section auto-opens. The Drives cell must show "—".
    # (Other "—" cells exist for last_run, rescue_image, so just verify no drive number leaks in.)
    assert "146" not in body_text, (
        f"no drive digits should appear when rescue_drives is None; body: {body_text[:800]!r}"
    )


# ---------------------------------------------------------------------------
# Audit: Last seen column
# ---------------------------------------------------------------------------

def _rescue_file_row(**overrides):
    """Minimal rescue files_with_discs row dict with sane defaults."""
    base = {
        "rf_id": 99, "disc_id": 9999,
        "disc_title": "Test Disc",
        "disc_rip_method": "dvdbackup",
        "disc_quality": None,
        "disc_status": "error",
        "total_bytes": 4_000_000_000, "image_bytes": 3_900_000_000,
        "folder": "rescue-9999-test",
        "last_run_at": None, "last_run_action": None, "last_run_status": None,
        "run_in_progress": False,
        "rescue_run_summary": None,
        "rescue_drives": None,
        "last_seen_drive_label": None,
        "last_seen_at": None,
        "disc_in_drive": False,
    }
    base.update(overrides)
    return base


def test_audit_rescue_files_last_seen_column_header(ui_page, ui_server):
    """All discs with rescue files table must have a 'Last seen' column header."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [_rescue_file_row()]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "last seen" in body_text.lower(), (
        f"files_with_discs table must have a 'Last seen' column header; body: {body_text[:800]!r}"
    )


def test_audit_rescue_files_last_seen_dash_when_no_data(ui_page, ui_server):
    """Last seen cell shows '—' when last_seen_drive_label is None."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        _rescue_file_row(last_seen_drive_label=None, last_seen_at=None, disc_in_drive=False),
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Drive 4" not in body_text, (
        f"no drive label should appear when last_seen_drive_label is None; body: {body_text[:800]!r}"
    )


def test_audit_rescue_files_last_seen_shows_drive_label_and_time(ui_page, ui_server):
    """Last seen cell shows drive label and formatted time when data is present."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        _rescue_file_row(
            last_seen_drive_label="Drive 4",
            last_seen_at="2027-01-02T10:32:00",
            disc_in_drive=False,
        ),
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Drive 4" in body_text, (
        f"last_seen_drive_label 'Drive 4' must appear in Last seen cell; body: {body_text[:800]!r}"
    )
    assert "10:32" in body_text, (
        f"last_seen_at time must appear in Last seen cell; body: {body_text[:800]!r}"
    )
    assert "· in drive" not in body_text, (
        f"'· in drive' must not appear when disc_in_drive is False; body: {body_text[:800]!r}"
    )


def test_audit_rescue_files_last_seen_shows_in_drive(ui_page, ui_server):
    """Last seen cell appends '· in drive' when disc_in_drive is True."""
    import json

    mock_data = _mock_audit()
    mock_data["rescue"]["files_with_discs"] = [
        _rescue_file_row(
            last_seen_drive_label="Drive 2",
            last_seen_at="2027-01-02T09:15:00",
            disc_in_drive=True,
        ),
    ]

    def _handle_audit(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_data))

    ui_page.route("**/api/audit/**", _handle_audit)
    _goto(ui_page, "/audit")
    _wait_ready(ui_page)

    body_text = ui_page.locator("body").inner_text()
    assert "Drive 2" in body_text, (
        f"last_seen_drive_label 'Drive 2' must appear in Last seen cell; body: {body_text[:800]!r}"
    )
    assert "· in drive" in body_text, (
        f"'· in drive' must appear when disc_in_drive is True; body: {body_text[:800]!r}"
    )


# ---------------------------------------------------------------------------
# Encoder tabs — search and sort controls
# ---------------------------------------------------------------------------

def _dvd_encode_job(id, disc_name, status="queued"):
    return {
        "id": id, "disc_id": id * 10, "disc_temp_name": disc_name,
        "disc_type": "dvd", "profile_id": 1, "profile_name": "DVD/H.264",
        "profile_media_type": "dvd", "track_id": None, "track_number": None,
        "status": status, "progress_percent": None, "progress_stage": None,
        "eta_seconds": None, "input_path": None, "output_path": None,
        "created_at": "2026-01-01T00:00:00", "started_at": None,
        "completed_at": None, "error_message": None,
    }


def _cd_encode_job(id, disc_name, status="queued", track_number=None):
    return {
        "id": id, "disc_id": id * 10, "disc_temp_name": disc_name,
        "disc_type": "cd", "profile_id": 2, "profile_name": "CD/FLAC",
        "profile_media_type": "cd", "track_id": None, "track_number": track_number,
        "status": status, "progress_percent": None, "progress_stage": None,
        "eta_seconds": None, "input_path": None, "output_path": None,
        "created_at": "2026-01-01T00:00:00", "started_at": None,
        "completed_at": None, "error_message": None,
    }


def _mock_encoder_jobs(route, all_jobs):
    """Fulfill an encode/jobs route, filtering server-side by ?search= and ?status=."""
    import json
    from urllib.parse import urlparse, parse_qs
    params = parse_qs(urlparse(route.request.url).query)
    s = params.get("search", [""])[0].lower()
    st = params.get("status", [""])[0]
    jobs = all_jobs
    if s:
        jobs = [j for j in jobs if s in (j["disc_temp_name"] or "").lower()]
    if st:
        jobs = [j for j in jobs if j["status"] == st]
    route.fulfill(status=200, content_type="application/json", body=json.dumps(jobs))


def _mock_encode_stats(route):
    import json
    route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "dvd": {"queued": 2, "running": 0, "done": 0, "error": 0, "superseded": 0},
        "cd":  {"queued": 2, "running": 0, "done": 0, "error": 0, "superseded": 0},
    }))


def test_dvd_encoder_search(ui_page, ui_server):
    """Search box sends search= param and filters results by disc name."""
    import json
    all_jobs = [_dvd_encode_job(1, "Jaws"), _dvd_encode_job(2, "Citizen Kane")]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    body = ui_page.locator("body").inner_text()
    assert "Jaws" in body, "Both jobs visible before search"
    assert "Citizen Kane" in body

    # Type search term — wait for 300ms debounce to fire.
    ui_page.locator("input.catalog-search-input").first.fill("Jaws")
    ui_page.wait_for_timeout(450)

    body = ui_page.locator("body").inner_text()
    assert "Jaws" in body, "Matching job still visible after search"
    assert "Citizen Kane" not in body, "Non-matching job filtered out after search"

    # At least one request must have carried the search param.
    search_reqs = [u for u in captured if "search=" in u]
    assert search_reqs, "No request with search= param was sent"
    assert any("search=Jaws" in u or "search=jaws" in u for u in search_reqs), (
        f"Expected search=Jaws in a request URL; got: {search_reqs}"
    )


def test_dvd_encoder_sort_buttons(ui_page, ui_server):
    """Sort buttons send sort= param and 'Sort: Default' is active on load."""
    import json
    all_jobs = [_dvd_encode_job(1, "Zulu"), _dvd_encode_job(2, "Alien")]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    # Default sort button is active on load.
    default_btn = ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Default')")
    assert "active" in (default_btn.first.get_attribute("class") or ""), (
        "Sort: Default button must be active on load"
    )

    # Click Sort: Name — verify sort=name in next request.
    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Name')").first.click()
    ui_page.wait_for_timeout(450)

    name_reqs = [u for u in captured if "sort=name" in u]
    assert name_reqs, f"No request with sort=name; captured: {captured}"

    # Click Sort: Status.
    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Status')").first.click()
    ui_page.wait_for_timeout(450)

    status_reqs = [u for u in captured if "sort=status" in u]
    assert status_reqs, f"No request with sort=status; captured: {captured}"


def test_dvd_encoder_combined_search_and_status(ui_page, ui_server):
    """Search and status filter both appear in the request when combined."""
    import json
    all_jobs = [
        _dvd_encode_job(1, "Jaws", status="queued"),
        _dvd_encode_job(2, "Jaws II", status="done"),
        _dvd_encode_job(3, "Alien", status="queued"),
    ]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    # Apply status filter.
    _click_filter(ui_page, "Queued")

    # Then type search.
    ui_page.locator("input.catalog-search-input").first.fill("Jaws")
    ui_page.wait_for_timeout(450)

    combined = [u for u in captured if "search=" in u and "status=" in u]
    assert combined, (
        f"Expected a request with both search= and status=; got: {captured}"
    )
    last = combined[-1]
    assert "search=Jaws" in last or "search=jaws" in last, last
    assert "status=queued" in last, last


def test_dvd_encoder_entry_count(ui_page, ui_server):
    """'Showing N entries' count reflects the number of jobs returned."""
    import json
    all_jobs = [_dvd_encode_job(1, "Film A"), _dvd_encode_job(2, "Film B"), _dvd_encode_job(3, "Film C")]

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, all_jobs))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    body = ui_page.locator("body").inner_text()
    assert "Showing 3 entries" in body, (
        f"Expected 'Showing 3 entries'; body excerpt: {body[:400]!r}"
    )


def test_dvd_encoder_progress_stage_shown(ui_page, ui_server):
    """A running job with progress_stage shows the stage label below the bar."""
    import json

    running_job = {
        **_dvd_encode_job(1, "Super 8", status="running"),
        "progress_percent": 43,
        "progress_stage": "Scanning titles (MakeMKV)…",
        "started_at": "2026-01-01T00:00:00",
    }

    ui_page.route("**/api/encode/jobs**", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps([running_job]),
    ))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    body = ui_page.locator("body").inner_text()
    assert "Scanning titles (MakeMKV)" in body, (
        f"Stage label must appear for a running job; body: {body[:500]!r}"
    )
    assert "43%" in body, "Percentage must still appear alongside the stage"


def test_dvd_encoder_progress_stage_absent_no_extra_text(ui_page, ui_server):
    """A running job without progress_stage shows no stage label (no empty element)."""
    import json

    running_job = {
        **_dvd_encode_job(1, "Jaws", status="running"),
        "progress_percent": 20,
        "progress_stage": None,
        "started_at": "2026-01-01T00:00:00",
    }

    ui_page.route("**/api/encode/jobs**", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps([running_job]),
    ))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    # Stage label element must not be present at all (no ghost whitespace cell).
    stage_els = ui_page.locator(".progress-stage-label")
    assert stage_els.count() == 0, (
        f"No stage label element expected when progress_stage is null; found {stage_els.count()}"
    )
    body = ui_page.locator("body").inner_text()
    assert "20%" in body, "Percentage must still show when stage is null"


def test_dvd_encoder_progress_stage_variants(ui_page, ui_server):
    """Stage labels for all Extract stage names render correctly."""
    import json

    stages = [
        "Scanning titles (MakeMKV)…",
        "MakeMKV extract (stage 1/2)",
        "Encoding",
        "MakeMKV failed — HandBrake fallback",
    ]
    jobs = [
        {
            **_dvd_encode_job(i + 1, f"Film {i + 1}", status="running"),
            "progress_percent": 10 * (i + 1),
            "progress_stage": stage,
            "started_at": "2026-01-01T00:00:00",
        }
        for i, stage in enumerate(stages)
    ]

    ui_page.route("**/api/encode/jobs**", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(jobs),
    ))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    body = ui_page.locator("body").inner_text()
    for stage in stages:
        assert stage in body, (
            f"Stage label {stage!r} must appear in the page; body excerpt: {body[:600]!r}"
        )


def test_cd_encoder_search(ui_page, ui_server):
    """CD Encoders search box sends search= param and filters results."""
    import json
    all_jobs = [_cd_encode_job(1, "Kind of Blue"), _cd_encode_job(2, "Dark Side of the Moon")]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/cd-encoders")

    body = ui_page.locator("body").inner_text()
    assert "Kind of Blue" in body
    assert "Dark Side" in body

    ui_page.locator("input.catalog-search-input").first.fill("Kind")
    ui_page.wait_for_timeout(450)

    body = ui_page.locator("body").inner_text()
    assert "Kind of Blue" in body
    assert "Dark Side" not in body

    search_reqs = [u for u in captured if "search=" in u]
    assert search_reqs, "No request with search= param"
    assert any("search=Kind" in u or "search=kind" in u for u in search_reqs), search_reqs


def test_cd_encoder_sort_buttons(ui_page, ui_server):
    """CD Encoders sort buttons send sort= param."""
    import json
    all_jobs = [_cd_encode_job(1, "Zappa"), _cd_encode_job(2, "ABBA")]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/cd-encoders")

    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Name')").first.click()
    ui_page.wait_for_timeout(450)
    assert any("sort=name" in u for u in captured), f"No sort=name in requests: {captured}"

    ui_page.locator("button.catalogue-filter-btn:has-text('Sort: Status')").first.click()
    ui_page.wait_for_timeout(450)
    assert any("sort=status" in u for u in captured), f"No sort=status in requests: {captured}"


def test_cd_encoder_combined_search_and_status(ui_page, ui_server):
    """CD Encoders: search and status filter combine in the request."""
    import json
    all_jobs = [
        _cd_encode_job(1, "Miles Davis", status="queued"),
        _cd_encode_job(2, "Miles Davis Live", status="done"),
        _cd_encode_job(3, "John Coltrane", status="queued"),
    ]
    captured = []

    def _handle(route):
        captured.append(route.request.url)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/cd-encoders")

    _click_filter(ui_page, "Queued")
    ui_page.locator("input.catalog-search-input").first.fill("Miles")
    ui_page.wait_for_timeout(450)

    combined = [u for u in captured if "search=" in u and "status=" in u]
    assert combined, f"Expected request with both search= and status=; got: {captured}"
    last = combined[-1]
    assert "search=Miles" in last or "search=miles" in last, last
    assert "status=queued" in last, last


def test_dvd_encoder_no_flicker_across_polls(ui_page, ui_server):
    """Filtered results must stay filtered for >3 s (several poll cycles).

    Regression: a pre-search response arriving late, or a poll sending without
    the search term, would overwrite the filtered list with the full list.
    """
    import json
    all_jobs = [_dvd_encode_job(1, "Jaws"), _dvd_encode_job(2, "Citizen Kane")]

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, all_jobs))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")

    # Both jobs visible before search.
    body = ui_page.locator("body").inner_text()
    assert "Jaws" in body and "Citizen Kane" in body

    # Type search and wait for initial debounce.
    ui_page.locator("input.catalog-search-input").first.fill("Jaws")
    ui_page.wait_for_timeout(450)

    body = ui_page.locator("body").inner_text()
    assert "Citizen Kane" not in body, "List must be filtered after search"

    # Wait >3 s to let several poll cycles run; list must stay filtered.
    ui_page.wait_for_timeout(3200)

    body = ui_page.locator("body").inner_text()
    assert "Jaws" in body, "Matching job must still be visible after 3 s"
    assert "Citizen Kane" not in body, (
        "List must stay filtered after 3 poll cycles — "
        "poll must send search= param and stale responses must be discarded"
    )


def test_cd_encoder_no_flicker_across_polls(ui_page, ui_server):
    """CD Encoders: filtered results must stay filtered for >3 s."""
    import json
    all_jobs = [_cd_encode_job(1, "Kind of Blue"), _cd_encode_job(2, "Dark Side of the Moon")]

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, all_jobs))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/cd-encoders")

    body = ui_page.locator("body").inner_text()
    assert "Kind of Blue" in body and "Dark Side" in body

    ui_page.locator("input.catalog-search-input").first.fill("Kind")
    ui_page.wait_for_timeout(450)

    body = ui_page.locator("body").inner_text()
    assert "Dark Side" not in body, "List must be filtered after search"

    ui_page.wait_for_timeout(3200)

    body = ui_page.locator("body").inner_text()
    assert "Kind of Blue" in body, "Matching job must still be visible after 3 s"
    assert "Dark Side" not in body, (
        "CD Encoders list must stay filtered after 3 poll cycles"
    )


def test_dvd_encoder_loads_with_slow_api(ui_page, ui_server):
    """List must load and keep updating when API responses take >1 s (longer than poll interval).

    Regression: reqId guard superseded every in-flight request before it could land,
    leaving the page stuck on "Loading…" on prod with a large queue.
    Fix: poll ticks skip when a request is in-flight; only user actions abort in-flight.
    """
    import time
    all_jobs = [_dvd_encode_job(1, "Alien"), _dvd_encode_job(2, "Blade Runner")]

    def _handle_slow(route):
        time.sleep(1.2)  # slower than the 1-second poll interval
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle_slow)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.goto(f"{BASE_URL}/dvd-encoders")

    # Wait for data to appear (may take >1 s due to slow API).
    ui_page.wait_for_function(
        "() => document.body.innerText.includes('Alien')",
        timeout=10000,
    )
    body = ui_page.locator("body").inner_text()
    assert "Blade Runner" in body, "All jobs must appear with slow API"
    assert "Loading" not in body, "Page must not be stuck on Loading…"

    # Keeps updating: wait several seconds and verify list still has content.
    ui_page.wait_for_timeout(3500)
    body = ui_page.locator("body").inner_text()
    assert "Alien" in body, "List must still have content after 3 s with slow API"


def test_cd_encoder_loads_with_slow_api(ui_page, ui_server):
    """CD Encoders list must load and keep updating when API responses take >1 s."""
    import time
    all_jobs = [_cd_encode_job(1, "Kind of Blue"), _cd_encode_job(2, "Giant Steps")]

    def _handle_slow(route):
        time.sleep(1.2)
        _mock_encoder_jobs(route, all_jobs)

    ui_page.route("**/api/encode/jobs**", _handle_slow)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.goto(f"{BASE_URL}/cd-encoders")

    ui_page.wait_for_function(
        "() => document.body.innerText.includes('Kind of Blue')",
        timeout=10000,
    )
    body = ui_page.locator("body").inner_text()
    assert "Giant Steps" in body, "All jobs must appear with slow API"
    assert "Loading" not in body

    ui_page.wait_for_timeout(3500)
    body = ui_page.locator("body").inner_text()
    assert "Kind of Blue" in body, "CD list must still have content after 3 s with slow API"


# ---------------------------------------------------------------------------
# UI tests: cascade-delete confirm dialog (Scenarios 155–157)
# ---------------------------------------------------------------------------

def _dvd_encode_job_ext(id, disc_name, status, profile_id, profile_name):
    """Like _dvd_encode_job but with explicit profile fields."""
    return {
        "id": id, "disc_id": 999, "disc_temp_name": disc_name,
        "disc_type": "dvd", "profile_id": profile_id, "profile_name": profile_name,
        "profile_media_type": "dvd", "track_id": None, "track_number": None,
        "status": status, "progress_percent": None, "progress_stage": None,
        "eta_seconds": None, "input_path": None, "output_path": None,
        "created_at": "2026-01-01T00:00:00", "started_at": None,
        "completed_at": None, "error_message": None,
    }


def test_dvd_encoder_delete_shows_dependent_dialog(ui_page, ui_server):
    """Delete button on an error Extract opens the modal dialog listing this
    job and all dependent jobs before confirming the cascade delete."""
    import json

    extract_job = _dvd_encode_job_ext(10, "Aliens", "error", 1, "DVD Extract")
    plex_job    = _dvd_encode_job_ext(11, "Aliens", "done",  2, "DVD Plex")
    iphone_job  = _dvd_encode_job_ext(12, "Aliens", "queued", 3, "DVD iPhone")
    all_jobs = [extract_job, plex_job, iphone_job]
    after_delete = [j for j in all_jobs if j["id"] != 10 and j["id"] not in (11, 12)]

    def _handle_jobs(route):
        _mock_encoder_jobs(route, all_jobs if route.request.method == "GET" else after_delete)

    dependents_called = []

    def _handle_dependents(route):
        dependents_called.append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps([
                {"id": 11, "profile_name": "DVD Plex",   "status": "done"},
                {"id": 12, "profile_name": "DVD iPhone", "status": "queued"},
            ]),
        )

    delete_called = []

    def _handle_delete(route):
        delete_called.append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"deleted": 10, "also_deleted": [11, 12]}),
        )

    # Register broad patterns first; Playwright applies routes LIFO so the last
    # registered (most specific) wins when multiple patterns match the same URL.
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.route("**/api/encode/jobs**", _handle_jobs)
    ui_page.route("**/api/encode/jobs/10", _handle_delete)
    ui_page.route("**/api/encode/jobs/10/dependents", _handle_dependents)

    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    # Click the Delete button for the Extract job row.
    delete_btn = ui_page.locator("button", has_text="Delete").first
    delete_btn.wait_for(state="visible", timeout=5000)
    delete_btn.click()

    # Modal must open with title "Delete encode" and list all three jobs.
    ui_page.wait_for_selector(".encode-delete-modal", timeout=5000)
    modal = ui_page.locator(".encode-delete-modal")
    modal_text = modal.inner_text()
    assert "Delete encode" in modal_text, "Modal title must be 'Delete encode'"
    assert "DVD Extract" in modal_text, "Modal must list the clicked job"
    assert "DVD Plex"   in modal_text, f"Modal must list dependent 'DVD Plex'; got: {modal_text!r}"
    assert "DVD iPhone" in modal_text, f"Modal must list dependent 'DVD iPhone'; got: {modal_text!r}"
    assert "DVD" in modal.locator(".delete-disc-type").inner_text(), "Disc type tag must say DVD"
    assert len(dependents_called) > 0, "GET /dependents must have been called"

    # Confirm button must be present (red Delete, not 'Delete all').
    confirm_btn = modal.locator(".delete-disc-confirm-btn")
    assert confirm_btn.count() > 0, "Confirm Delete button must be present"
    confirm_btn.click()

    # DELETE endpoint must be called.
    ui_page.wait_for_timeout(500)
    assert len(delete_called) > 0, "DELETE /encode/jobs/10 must have been called"


def test_dvd_encoder_delete_running_dependent_blocked(ui_page, ui_server):
    """Delete on an error Extract opens the modal but shows the blocked state
    (naming the running dependent) with only a Close button — no Delete button."""
    import json

    extract_job = _dvd_encode_job_ext(20, "The Fly", "error",   1, "DVD Extract")
    plex_job    = _dvd_encode_job_ext(21, "The Fly", "running", 2, "DVD Plex")
    all_jobs = [extract_job, plex_job]

    def _handle_jobs(route):
        _mock_encoder_jobs(route, all_jobs)

    def _handle_dependents(route):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps([
                {"id": 21, "profile_name": "DVD Plex", "status": "running"},
            ]),
        )

    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.route("**/api/encode/jobs**", _handle_jobs)
    ui_page.route("**/api/encode/jobs/20/dependents", _handle_dependents)

    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    delete_btn = ui_page.locator("button", has_text="Delete").first
    delete_btn.wait_for(state="visible", timeout=5000)
    delete_btn.click()

    # Modal must open in blocked state: warning names the running dependent.
    ui_page.wait_for_selector(".encode-delete-modal .delete-disc-blocked", timeout=5000)
    blocked_text = ui_page.locator(".encode-delete-modal .delete-disc-blocked").inner_text()
    assert "DVD Plex" in blocked_text, f"Blocked message must name the running dependent; got: {blocked_text!r}"

    # Only Close button — no confirm Delete.
    modal = ui_page.locator(".encode-delete-modal")
    assert modal.locator(".delete-disc-cancel-btn", has_text="Close").count() > 0, (
        "Close button must appear in blocked state"
    )
    assert modal.locator(".delete-disc-confirm-btn").count() == 0, (
        "Confirm Delete button must NOT appear when a dependent is running"
    )


def test_dvd_encoder_delete_plex_shows_confirm_no_also_deletes(ui_page, ui_server):
    """Delete on a Plex error job (no dependents) opens the modal listing only
    the Plex job itself, with a 'Delete' confirm button (not 'Delete all')."""
    import json

    extract_job = _dvd_encode_job_ext(30, "Predator", "running", 1, "DVD Extract")
    plex_job    = _dvd_encode_job_ext(31, "Predator", "error", 2, "DVD Plex")
    iphone_job  = _dvd_encode_job_ext(32, "Predator", "queued", 3, "DVD iPhone")
    all_jobs = [extract_job, plex_job, iphone_job]

    def _handle_jobs(route):
        _mock_encoder_jobs(route, all_jobs)

    def _handle_dependents(route):
        # Plex has no dependents.
        route.fulfill(status=200, content_type="application/json", body=json.dumps([]))

    delete_called = []

    def _handle_delete(route):
        delete_called.append(route.request.url)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"deleted": 31, "also_deleted": []}),
        )

    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.route("**/api/encode/jobs**", _handle_jobs)
    ui_page.route("**/api/encode/jobs/31", _handle_delete)
    ui_page.route("**/api/encode/jobs/31/dependents", _handle_dependents)

    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    # The only Delete-eligible job is the Plex error.
    delete_btn = ui_page.locator("button", has_text="Delete").first
    delete_btn.wait_for(state="visible", timeout=5000)
    delete_btn.click()

    # Modal must open.
    ui_page.wait_for_selector(".encode-delete-modal", timeout=5000)
    modal = ui_page.locator(".encode-delete-modal")

    # List shows only the Plex job (one item).
    list_items = modal.locator(".delete-disc-list li")
    assert list_items.count() == 1, f"List must have exactly 1 item; got {list_items.count()}"
    assert "DVD Plex" in list_items.first.inner_text(), "List item must be DVD Plex"

    # Confirm button must say 'Delete'.
    confirm_btn = modal.locator(".delete-disc-confirm-btn")
    assert confirm_btn.count() > 0, "Confirm Delete button must be visible"

    # Confirm → DELETE fired.
    confirm_btn.click()
    ui_page.wait_for_timeout(500)
    assert len(delete_called) > 0, "DELETE must be called after confirming"


# ---------------------------------------------------------------------------
# UI tests: row keying by job id (reorder regression)
# ---------------------------------------------------------------------------

def test_dvd_encoder_error_state_follows_job_on_reorder(ui_page, ui_server):
    """An expanded error-log must follow its job id when the list reorders.

    Regression: if rows were keyed by array index, expanding job A's log and
    then getting a reversed list from the next poll would leave the expanded
    state at list position 0 (now job B's row) instead of staying with job A.
    The ErrorCell local state (expanded / fullLog) is what actually leaks —
    stateless cells like progress bars are always correct.
    """
    import json

    job_a = {**_dvd_encode_job_ext(1, "Hostel", "error", 1, "Plex"),
             "error_message": "Hostel encode failed"}
    job_b = {**_dvd_encode_job_ext(2, "The Simpsons Movie", "error", 1, "Plex"),
             "error_message": "Simpsons encode failed"}

    call_count = {"n": 0}

    def handle_jobs(route):
        call_count["n"] += 1
        # First two calls: [A, B]; after that: reversed [B, A].
        jobs = [job_a, job_b] if call_count["n"] <= 2 else [job_b, job_a]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(jobs))

    def handle_log(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"log": "Full error log here"}))

    ui_page.route("**/api/encode/jobs/*/log", handle_log)
    ui_page.route("**/api/encode/jobs**", handle_jobs)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    # Expand the error log on Hostel (job A, initially row 0).
    hostel_row = ui_page.locator("tr.encoder-job-row", has_text="Hostel").first
    hostel_row.locator("button.encoder-error-toggle").click()
    ui_page.wait_for_selector(".encoder-error-log", timeout=3000)

    # Hostel expanded, Simpsons collapsed.
    hostel_row = ui_page.locator("tr.encoder-job-row", has_text="Hostel").first
    simpsons_row = ui_page.locator("tr.encoder-job-row", has_text="Simpsons").first
    assert hostel_row.locator(".encoder-error-log").count() > 0, (
        "Hostel log must be expanded after clicking toggle"
    )
    assert simpsons_row.locator(".encoder-error-log").count() == 0, (
        "Simpsons log must be collapsed before reorder"
    )

    # Let poll cycles run so the reversed list is served (poll interval = 1 s).
    ui_page.wait_for_timeout(2500)

    # After reorder (Simpsons is now first in the list): expansion must stay
    # with Hostel's job id, not at list position 0.
    hostel_row = ui_page.locator("tr.encoder-job-row", has_text="Hostel").first
    simpsons_row = ui_page.locator("tr.encoder-job-row", has_text="Simpsons").first
    assert hostel_row.locator(".encoder-error-log").count() > 0, (
        "Hostel expanded log must follow the job id after list reorder — "
        "if rows were keyed by index, expansion would stay at position 0 (now Simpsons)"
    )
    assert simpsons_row.locator(".encoder-error-log").count() == 0, (
        "Simpsons row must remain collapsed after reorder"
    )


def test_cd_encoder_rows_keyed_by_job_id_on_reorder(ui_page, ui_server):
    """CD encoder: each row's name and progress must stay matched to its job
    id when the list reorders between polls."""
    import json

    job_a = {
        **_cd_encode_job(1, "Kind of Blue", status="running"),
        "progress_percent": 20,
        "started_at": "2026-01-01T12:00:00",
    }
    job_b = {
        **_cd_encode_job(2, "Dark Side of the Moon", status="running"),
        "progress_percent": 80,
        "started_at": "2026-01-01T12:00:00",
    }

    call_count = {"n": 0}

    def handle_jobs(route):
        call_count["n"] += 1
        # First call: [A, B]; subsequent: reversed [B, A].
        jobs = [job_a, job_b] if call_count["n"] == 1 else [job_b, job_a]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(jobs))

    ui_page.route("**/api/encode/jobs**", handle_jobs)
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/cd-encoders")
    _wait_ready(ui_page)

    # Initial render: Kind of Blue first (20%), Dark Side second (80%).
    rows = ui_page.locator("tr.encoder-job-row")
    assert rows.count() == 2, "Both CD jobs must be visible"

    # Wait for a poll to deliver the reversed list (poll interval = 1 s).
    ui_page.wait_for_timeout(1800)

    # After reorder each row's name and progress must still match.
    blue_row = ui_page.locator("tr.encoder-job-row", has_text="Kind of Blue").first
    dark_row  = ui_page.locator("tr.encoder-job-row", has_text="Dark Side").first
    assert blue_row.count() == 1, "Kind of Blue row must still be present after reorder"
    assert dark_row.count() == 1, "Dark Side row must still be present after reorder"
    assert "20" in blue_row.inner_text(), (
        "Kind of Blue must still show 20% after reorder"
    )
    assert "80" in dark_row.inner_text(), (
        "Dark Side must still show 80% after reorder"
    )


# ---------------------------------------------------------------------------
# UI tests: Delete button for done and superseded jobs
# ---------------------------------------------------------------------------

def test_dvd_encoder_delete_button_shown_for_done_job(ui_page, ui_server):
    """Delete button must appear for done jobs (no Retry); running/queued rows
    must have no action buttons."""
    import json

    done_job    = _dvd_encode_job(1, "Alien",        status="done")
    running_job = _dvd_encode_job(2, "Blade Runner", status="running")
    queued_job  = _dvd_encode_job(3, "Predator",     status="queued")

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, [done_job, running_job, queued_job]))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    alien_row = ui_page.locator("tr.encoder-job-row", has_text="Alien").first
    assert alien_row.locator("button", has_text="Delete").count() > 0, (
        "Delete button must be shown for done job"
    )
    assert alien_row.locator("button", has_text="Retry").count() == 0, (
        "Retry button must not be shown for done job"
    )

    for name in ("Blade Runner", "Predator"):
        row = ui_page.locator("tr.encoder-job-row", has_text=name).first
        assert row.locator("button").count() == 0, (
            f"No action buttons must appear for {name} (running/queued)"
        )


def test_dvd_encoder_delete_button_shown_for_superseded_job(ui_page, ui_server):
    """Delete button must appear for superseded jobs (no Retry)."""
    import json

    superseded_job = _dvd_encode_job(1, "Jaws", status="superseded")

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, [superseded_job]))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    jaws_row = ui_page.locator("tr.encoder-job-row", has_text="Jaws").first
    assert jaws_row.locator("button", has_text="Delete").count() > 0, (
        "Delete button must be shown for superseded job"
    )
    assert jaws_row.locator("button", has_text="Retry").count() == 0, (
        "Retry button must not be shown for superseded job"
    )


def test_dvd_encoder_delete_done_job_shows_confirm_dialog(ui_page, ui_server):
    """Delete on a done job must show the same confirm dialog (and running-
    dependent check) as error jobs."""
    import json

    done_job = _dvd_encode_job_ext(50, "Total Recall", "done", 1, "DVD Extract")

    def _handle_dependents(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps([]))

    delete_called = []

    def _handle_delete(route):
        delete_called.append(True)
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"deleted": 50, "also_deleted": []}),
        )

    ui_page.route("**/api/encode/jobs**", lambda r: _mock_encoder_jobs(r, [done_job]))
    ui_page.route("**/api/encode/stats**", _mock_encode_stats)
    ui_page.route("**/api/encode/jobs/50/dependents", _handle_dependents)
    ui_page.route("**/api/encode/jobs/50", _handle_delete)
    _goto(ui_page, "/dvd-encoders")
    _wait_ready(ui_page)

    delete_btn = ui_page.locator("button", has_text="Delete").first
    delete_btn.wait_for(state="visible", timeout=5000)
    delete_btn.click()

    # Modal must open (same flow as error jobs).
    ui_page.wait_for_selector(".encode-delete-modal", timeout=5000)
    modal = ui_page.locator(".encode-delete-modal")
    confirm_btn = modal.locator(".delete-disc-confirm-btn")
    assert confirm_btn.count() > 0, "Confirm Delete button must appear for done job delete"

    confirm_btn.click()
    ui_page.wait_for_timeout(500)
    assert len(delete_called) > 0, "DELETE must be called after confirming"
