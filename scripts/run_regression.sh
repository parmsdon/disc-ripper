#!/usr/bin/env bash
# Run both regression suites against the dedicated test database (discripper_test).
# Never connects to discripper_dev or discripper_prod.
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

set -euo pipefail

cd "$(dirname "$0")/.."

export DISCRIPPER_ENV=test

exec venv/bin/python3 -m pytest tests/test_dvd_regression.py tests/test_cd_regression.py -v "$@"
