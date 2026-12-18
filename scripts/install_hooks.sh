#!/usr/bin/env bash
# Install the repo's git hooks into the path git actually uses.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
dest="$(git rev-parse --git-path hooks)"
mkdir -p "$dest"
install -m 0755 "$root/scripts/hooks/commit-msg" "$dest/commit-msg"
echo "installed commit-msg into $dest"
