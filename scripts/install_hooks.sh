#!/usr/bin/env bash
# Install git hooks by symlinking scripts/hooks/* into .git/hooks/.
# Safe to re-run — existing symlinks are overwritten; non-hook files are untouched.

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
HOOKS_SRC="$REPO_ROOT/scripts/hooks"
HOOKS_DST="$REPO_ROOT/.git/hooks"

for hook in "$HOOKS_SRC"/*; do
    name="$(basename "$hook")"
    target="$HOOKS_DST/$name"
    # Relative symlink so the repo can live at any absolute path.
    ln -sf "../../scripts/hooks/$name" "$target"
    chmod +x "$hook"
    echo "Installed: .git/hooks/$name -> scripts/hooks/$name"
done
