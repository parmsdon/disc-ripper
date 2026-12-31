"""
Smoke tests for scripts/ — verifies that every DB-touching script with a
dry-run mode can be imported, connects to the DB, and exits cleanly.

Catches the class of error where a script calls a helper with the wrong
signature (e.g. get_db_url() instead of get_db_url(cfg)), or references a
module that doesn't exist.  Runs against discripper_test only (never dev or prod).
"""
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
PYTHON = sys.executable

# (test_id, script_filename, extra_args)
# test_id distinguishes flag combinations; script_filename is the .py file.
# Every entry must exit 0 and must NOT write any data (dry-run mode).
_DRY_RUN_SCRIPTS = [
    ("fix_cancelled_discs.py",
        "fix_cancelled_discs.py",           ["--dry-run"]),
    ("backfill_volume_labels.py",
        "backfill_volume_labels.py",         ["--dry-run"]),
    ("backfill_dvd_ids.py",
        "backfill_dvd_ids.py",               ["--dry-run"]),
    ("backfill_rip_job_outcomes.py",
        "backfill_rip_job_outcomes.py",      ["--dry-run"]),
    ("backfill_rip_job_outcomes.py --force",
        "backfill_rip_job_outcomes.py",      ["--dry-run", "--force"]),
    ("backfill_rip_job_outcomes.py --fix-imports",
        "backfill_rip_job_outcomes.py",      ["--dry-run", "--fix-imports"]),
    ("backfill_unreadable_bytes.py",
        "backfill_unreadable_bytes.py",      ["--dry-run"]),
    ("backfill_unreadable_bytes.py --main-title",
        "backfill_unreadable_bytes.py",      ["--dry-run", "--main-title"]),
    ("backfill_rescue_unreadable.py",
        "backfill_rescue_unreadable.py",     ["--dry-run"]),
    ("backfill_rescue_main_title.py",
        "backfill_rescue_main_title.py",     ["--dry-run"]),
    ("backfill_rescue_main_title.py --recompute",
        "backfill_rescue_main_title.py",     ["--recompute", "--dry-run"]),
    ("backfill_installed_rip_job.py",
        "backfill_installed_rip_job.py",     ["--dry-run"]),
    ("bulk_import.py",
        "bulk_import.py",                    ["--dry-run"]),
    ("generate_library.py",
        "generate_library.py",               ["--dry-run"]),
]


@pytest.mark.parametrize(
    "test_id,script,extra_args",
    _DRY_RUN_SCRIPTS,
    ids=[tid for tid, _, _ in _DRY_RUN_SCRIPTS],
)
def test_script_dry_run(_engine, test_id, script, extra_args):
    """Script must exit 0 in dry-run mode against discripper_test."""
    result = subprocess.run(
        [PYTHON, str(SCRIPTS_DIR / script)] + extra_args,
        env={**__import__("os").environ, "DISCRIPPER_ENV": "test"},
        capture_output=True,
        text=True,
        cwd=str(PROJECT_ROOT),
    )
    assert result.returncode == 0, (
        f"{test_id} exited {result.returncode}\n"
        f"stdout: {result.stdout[-1000:]}\n"
        f"stderr: {result.stderr[-1000:]}"
    )


def test_fingerprint_disc_help():
    """fingerprint_disc.py --help must exit 0 (import + argparse smoke test)."""
    import os
    result = subprocess.run(
        [PYTHON, str(SCRIPTS_DIR / "fingerprint_disc.py"), "--help"],
        env={**os.environ, "DISCRIPPER_ENV": "test"},
        capture_output=True,
        text=True,
        cwd=str(PROJECT_ROOT),
    )
    assert result.returncode == 0, (
        f"fingerprint_disc.py --help exited {result.returncode}\n"
        f"stderr: {result.stderr[-500:]}"
    )
    assert "--device" in result.stdout


def test_decrypt_dvd_image_help():
    """decrypt_dvd_image.py --help must exit 0 (import + argparse smoke test)."""
    import os
    result = subprocess.run(
        [PYTHON, str(SCRIPTS_DIR / "decrypt_dvd_image.py"), "--help"],
        env={**os.environ, "DISCRIPPER_ENV": "test"},
        capture_output=True,
        text=True,
        cwd=str(PROJECT_ROOT),
    )
    assert result.returncode == 0, (
        f"decrypt_dvd_image.py --help exited {result.returncode}\n"
        f"stderr: {result.stderr[-500:]}"
    )
    assert "--dry-run" in result.stdout
