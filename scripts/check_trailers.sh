#!/usr/bin/env bash
# Fail when any commit message in the given range carries an AI co-author trailer
# or a "Generated with" line. Usage: scripts/check_trailers.sh [<rev-range>]
# With no argument it checks the whole history of HEAD.
set -euo pipefail
range="${1:-HEAD}"
count="$(git rev-list --count "$range")"
if [ "$count" -lt 1 ]; then
  echo "check_trailers: walked 0 commits in '$range' (want at least 1)" >&2
  exit 1
fi
bad="$(git log --format='%H%n%B' "$range" | grep -i -n -E '^co-authored-by:|generated with|🤖' || true)"
if [ -n "$bad" ]; then
  echo "check_trailers: forbidden trailer or attribution line found:" >&2
  echo "$bad" >&2
  echo "fix: remove the line with 'git commit --amend' (or rebase), then push again" >&2
  exit 1
fi
echo "check_trailers: OK, $count commits walked in '$range'"
