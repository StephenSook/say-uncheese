#!/usr/bin/env bash
# Write requirements-worker.txt: the worker's runtime packages with every wheel hash,
# for Linux x86_64 (manylinux 2.28) and Python 3.12. Needs uv and network access.
# usage: scripts/lock_worker.sh [--check]
set -euo pipefail
cd "$(dirname "$0")/.."
out=requirements-worker.txt
args=(pip compile requirements-worker.in --generate-hashes --no-header --quiet
  --python-version 3.12 --python-platform x86_64-manylinux_2_28)
if [ "${1:-}" = "--check" ]; then
  tmp=$(mktemp)
  uv "${args[@]}" -o "$tmp"
  if cmp -s "$tmp" "$out"; then echo "requirements-worker.txt matches requirements-worker.in"; else echo "requirements-worker.txt is stale" >&2; exit 1; fi
  exit 0
fi
uv "${args[@]}" -o "$out"
echo "wrote $out"
