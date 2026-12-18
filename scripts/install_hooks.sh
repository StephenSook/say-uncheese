#!/usr/bin/env bash
# Install the repo's git hooks into the path git actually uses.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
dest="$(git rev-parse --git-path hooks)"
mkdir -p "$dest"
for h in commit-msg pre-commit; do
  install -m 0755 "$root/scripts/hooks/$h" "$dest/$h"
done
echo "installed commit-msg and pre-commit into $dest"
