#!/usr/bin/env bash
# Run all regression suites (DVD + CD + UI) against the dedicated test database
# (discripper_test).  Never connects to discripper_dev or discripper_prod.
#
# Usage:
#   scripts/run_regression.sh          # run from project root
#
# One-time DB setup (run once on the DB server as a superuser):
#   createdb -O discripper discripper_test
#   # or:  CREATE DATABASE discripper_test OWNER discripper;
#
# After that, tests/conftest.py migrates the test DB and seeds reference data
# automatically on each session start.
#
# UI baselines: if tests/ui_baselines/ is empty the UI suite skips each test
# and writes the initial baselines; re-run once more to compare.
# To intentionally update baselines, run scripts/update_ui_baselines.sh (must
# be listed and approved in the plan first).

set -euo pipefail

cd "$(dirname "$0")/.."

export DISCRIPPER_ENV=test

venv/bin/python3 -m pytest \
  tests/test_dvd_regression.py \
  tests/test_cd_regression.py \
  tests/test_ui_regression.py \
  -v "$@"
