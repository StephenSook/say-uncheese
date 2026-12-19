#!/usr/bin/env bash
# Scan every commit on every ref with gitleaks and fail unless the scanned count matches
# the history. GITLEAKS names the binary (default: gitleaks on PATH).
set -euo pipefail
cd "$(dirname "$0")/.."
bin="${GITLEAKS:-gitleaks}"
out="$(mktemp)"
trap 'rm -f "$out"' EXIT
want="$(git rev-list --all --no-merges --count)"
if ! "$bin" git --log-opts="--all" --redact --no-banner --no-color . > "$out" 2>&1; then
  cat "$out"
  exit 1
fi
cat "$out"
got="$(sed -n -E 's/.* ([0-9]+) commits scanned.*/\1/p' "$out")"
echo "gitleaks scanned ${got:-none} of $want commits"
[ "${got:-0}" -ge 1 ] || { echo "gitleaks scanned no commits"; exit 1; }
[ "$got" -eq "$want" ] || { echo "gitleaks scanned $got commits, the history has $want"; exit 1; }
