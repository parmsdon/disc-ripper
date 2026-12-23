"""
Regression tests for main-title unreadable-byte calculations.

TMNT disc 741 / rip job 925: 628 MB total loss, 280 'Error reading VTS_01_2.VOB'
and 375 'Error reading VTS_01_3.VOB' events in the dvdbackup log; isoinfo output
carries ISO 9660 ';1' version suffixes on filenames.

Previously returned 0 due to two bugs:
1. _isoinfo_vts_sizes picked up link count (1) instead of file size — the
   first non-zero integer in a line like
       -r--r--r--   1 0  0  1073709056 Oct 10 2001 VTS_01_1.VOB;1
   is '1' (link count), not the 10-digit size.
2. _compute_main_title_loss used an _ERR_RE that looked for 'count N' on the
   same line as the VTS filename; dvdbackup puts 'Error reading … VTS_XX_Y.VOB'
   and 'padding N blocks' on separate consecutive lines.
"""
import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

# Load backfill script without executing main()
_spec = importlib.util.spec_from_file_location(
    "backfill_unreadable_bytes",
    PROJECT_ROOT / "scripts" / "backfill_unreadable_bytes.py",
)
_bfmod = importlib.util.module_from_spec(_spec)
sys.modules["backfill_unreadable_bytes"] = _bfmod
_spec.loader.exec_module(_bfmod)

_isoinfo_vts_sizes = _bfmod._isoinfo_vts_sizes
_compute_main_title_loss = _bfmod._compute_main_title_loss
_parse_vts_loss = _bfmod._parse_vts_loss

# Realistic isoinfo -l output for a TMNT-style disc:
#   VTS_01: 4 VOBs ≈ 3.97 GB (main feature)
#   VTS_02: 1 VOB  ≈  18 MB (menu)
_ISOINFO_TMNT = """\
   Directory listing of /VIDEO_TS/

-r--r--r--   1    0    0            305 Oct 10 2001 VIDEO_TS.BUP;1
-r--r--r--   1    0    0            305 Oct 10 2001 VIDEO_TS.IFO;1
-r--r--r--   1    0    0  1073709056 Oct 10 2001 VTS_01_1.VOB;1
-r--r--r--   1    0    0  1073709056 Oct 10 2001 VTS_01_2.VOB;1
-r--r--r--   1    0    0  1073709056 Oct 10 2001 VTS_01_3.VOB;1
-r--r--r--   1    0    0   750000000 Oct 10 2001 VTS_01_4.VOB;1
-r--r--r--   1    0    0    18874368 Oct 10 2001 VTS_02_1.VOB;1
"""


def _mock_isoinfo(stdout: str) -> MagicMock:
    r = MagicMock()
    r.returncode = 0
    r.stdout = stdout
    return r


# ---------------------------------------------------------------------------
# _isoinfo_vts_sizes
# ---------------------------------------------------------------------------

def test_isoinfo_vts_sizes_uses_file_size_not_link_count():
    """Size field is the large decimal before the date, not the link count (1)."""
    with patch.object(_bfmod.subprocess, "run", return_value=_mock_isoinfo(_ISOINFO_TMNT)):
        sizes = _isoinfo_vts_sizes("/fake.iso")

    assert sizes is not None
    assert sizes[1] == 1073709056 * 3 + 750000000  # four VTS_01 VOBs
    assert sizes[2] == 18874368                     # one VTS_02 VOB
    assert sizes[1] > sizes[2]                      # VTS_01 is the main title


def test_isoinfo_vts_sizes_ignores_non_vob_entries():
    """VIDEO_TS.BUP and VIDEO_TS.IFO must not appear in the result."""
    with patch.object(_bfmod.subprocess, "run", return_value=_mock_isoinfo(_ISOINFO_TMNT)):
        sizes = _isoinfo_vts_sizes("/fake.iso")
    assert 0 not in sizes  # no VTS number 0
    assert set(sizes.keys()) == {1, 2}


# ---------------------------------------------------------------------------
# _parse_vts_loss  (pure — no subprocess)
# ---------------------------------------------------------------------------

def _build_tmnt_log(vts01_2_events: int, vts01_3_events: int, vts02_events: int = 1) -> str:
    """Build a synthetic dvdbackup log matching the TMNT error pattern."""
    lines = []
    for i in range(vts01_2_events):
        lines.append(f"Error reading VTS_01_2.VOB at block {100000 + i * 1200}")
        lines.append(f"padding 1024 blocks starting at block {100000 + i * 1200}")
    for i in range(vts01_3_events):
        lines.append(f"Error reading VTS_01_3.VOB at block {200000 + i * 800}")
        lines.append(f"padding 512 blocks starting at block {200000 + i * 800}")
    for i in range(vts02_events):
        lines.append(f"Error reading VTS_02_1.VOB at block {400000 + i * 300}")
        lines.append(f"padding 256 blocks starting at block {400000 + i * 300}")
    return "\n".join(lines)


def test_parse_vts_loss_tmnt_regression():
    """TMNT: 280 VTS_01_2 + 375 VTS_01_3 events → non-zero main-title bytes."""
    log = _build_tmnt_log(280, 375)
    expected = (280 * 1024 + 375 * 512) * 2048
    assert _parse_vts_loss(log, main_vts=1) == expected


def test_parse_vts_loss_excludes_menu_vts():
    """VTS_02 (menu) errors must not contribute to the main-title figure."""
    log = _build_tmnt_log(0, 0, vts02_events=10)
    assert _parse_vts_loss(log, main_vts=1) == 0


def test_parse_vts_loss_mixed():
    """Only VTS_01 blocks count; menu blocks are excluded."""
    log = _build_tmnt_log(2, 3, vts02_events=5)
    expected = (2 * 1024 + 3 * 512) * 2048
    result = _parse_vts_loss(log, main_vts=1)
    assert result == expected
    menu_loss = 5 * 256 * 2048
    assert result < result + menu_loss  # sanity


# ---------------------------------------------------------------------------
# _compute_main_title_loss  (integration: isoinfo + log)
# ---------------------------------------------------------------------------

def test_compute_main_title_loss_tmnt_regression():
    """
    End-to-end: isoinfo output with ';1' names, separate-line dvdbackup errors
    → non-zero main-title figure (TMNT regression, was returning 0).
    """
    log = _build_tmnt_log(280, 375)
    expected = (280 * 1024 + 375 * 512) * 2048

    with patch.object(_bfmod.subprocess, "run", return_value=_mock_isoinfo(_ISOINFO_TMNT)):
        result = _compute_main_title_loss(log, "/fake/disc_741.iso")

    assert result is not None, "Should not return None when isoinfo succeeds"
    assert result > 0, "Main-title loss should be non-zero (TMNT regression)"
    assert result == expected


def test_compute_main_title_loss_menu_only_returns_zero():
    """When only menu VTS has errors, main-title loss is 0."""
    log = _build_tmnt_log(0, 0, vts02_events=5)

    with patch.object(_bfmod.subprocess, "run", return_value=_mock_isoinfo(_ISOINFO_TMNT)):
        result = _compute_main_title_loss(log, "/fake/disc_741.iso")

    assert result == 0


def test_compute_main_title_loss_isoinfo_failure_returns_none():
    """If isoinfo fails, return None rather than 0."""
    fail = MagicMock()
    fail.returncode = 1
    fail.stdout = ""
    log = _build_tmnt_log(10, 10)

    with patch.object(_bfmod.subprocess, "run", return_value=fail):
        result = _compute_main_title_loss(log, "/fake/disc_741.iso")

    assert result is None
