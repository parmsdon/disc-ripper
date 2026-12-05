#!/usr/bin/env bash
# Update committed UI screenshot and text baselines.
#
# IMPORTANT: Updating baselines overwrites what the CI comparison checks against.
# This must be listed and approved in the plan before running.
#
# Usage:
#   scripts/update_ui_baselines.sh
#
# After running, review the diff:
#   git diff --stat tests/ui_baselines/
#   git diff --word-diff tests/ui_baselines/discord_board.txt
#
# Then commit the updated baselines separately from any code changes.

set -euo pipefail
cd "$(dirname "$0")/.."

echo "Deleting existing UI baselines..."
rm -f tests/ui_baselines/*.png tests/ui_baselines/*.txt

echo "Running UI regression suite to regenerate baselines..."
export DISCRIPPER_ENV=test
venv/bin/python3 -m pytest tests/test_ui_regression.py -v

echo ""
echo "Baselines regenerated. Review changes:"
echo "  git diff --stat tests/ui_baselines/"
