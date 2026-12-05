#!/usr/bin/env bash
# Promote reviewed UI baselines to the committed baseline set.
#
# IMPORTANT: Updating baselines overwrites what the CI comparison checks against.
# This must be listed and approved in the plan before running.
#
# Workflow:
#   1. Generate review baselines (does NOT touch committed baselines):
#        REVIEW_BASELINES=1 DISCRIPPER_ENV=test \
#          venv/bin/python3 -m pytest tests/test_ui_regression.py -v
#
#   2. Inspect tests/ui_baselines_review/ — verify screenshots look correct.
#
#   3. After approval, run this script to promote them:
#        scripts/update_ui_baselines.sh
#
#   4. Review the diff and commit separately from any code changes:
#        git diff --stat tests/ui_baselines/
#        git diff --word-diff tests/ui_baselines/discord_board.txt

set -euo pipefail
cd "$(dirname "$0")/.."

REVIEW_DIR="tests/ui_baselines_review"
BASELINE_DIR="tests/ui_baselines"

if [ ! -d "$REVIEW_DIR" ] || [ -z "$(ls -A "$REVIEW_DIR" 2>/dev/null)" ]; then
  echo "No review baselines found in $REVIEW_DIR."
  echo "Run the review capture first:"
  echo "  REVIEW_BASELINES=1 DISCRIPPER_ENV=test venv/bin/python3 -m pytest tests/test_ui_regression.py -v"
  exit 1
fi

echo "Promoting $REVIEW_DIR → $BASELINE_DIR ..."
mkdir -p "$BASELINE_DIR"
cp "$REVIEW_DIR"/*.png "$BASELINE_DIR/" 2>/dev/null || true
cp "$REVIEW_DIR"/*.txt "$BASELINE_DIR/" 2>/dev/null || true

echo ""
echo "Done. Review changes before committing:"
echo "  git diff --stat $BASELINE_DIR/"
echo "  git diff --word-diff $BASELINE_DIR/discord_board.txt"
