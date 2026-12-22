#!/usr/bin/env bash
# Scan every commit on every ref with gitleaks and fail unless the scanned count matches
# the history. GITLEAKS names the binary (default: gitleaks on PATH).
set -euo pipefail
cd "$(dirname "$0")/.."
bin="${GITLEAKS:-gitleaks}"
out="$(mktemp)"
trap 'rm -f "$out"' EXIT
# gitleaks reads patches. Without --text, git gives no patch for a binary file or a file
# that .gitattributes marks binary, so its content goes unscanned. --text diffs every file
# as text. Only a commit that changes no file has no content, so it is not expected.
want="$(git log --all --no-merges --text --format=tformat:@ --numstat | awk '
  /^@/ { n += changed; changed = 0; next }
  NF { changed = 1 }
  END { print n + changed }')"
if ! "$bin" git --log-opts="--all --text" --redact --no-banner --no-color . > "$out" 2>&1; then
  cat "$out"
  exit 1
fi
cat "$out"
got="$(sed -n -E 's/.* ([0-9]+) commits scanned.*/\1/p' "$out")"
echo "gitleaks scanned ${got:-none} of $want commits that change a file"
[ "${got:-0}" -ge 1 ] || { echo "gitleaks scanned no commits"; exit 1; }
[ "$got" -eq "$want" ] || { echo "gitleaks scanned $got commits, the history has $want"; exit 1; }
