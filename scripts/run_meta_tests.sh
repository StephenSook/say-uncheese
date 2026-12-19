#!/usr/bin/env bash
# Run every tests/meta/test_*.sh and fail if fewer than the floor ran.
set -euo pipefail
cd "$(dirname "$0")/.."
floor=10
n=0
for t in tests/meta/test_*.sh; do
  echo "== $t"
  bash "$t"
  n=$((n + 1))
done
[ "$n" -ge "$floor" ] || { echo "only $n meta tests ran (want at least $floor)"; exit 1; }
echo "meta tests: $n ran"
