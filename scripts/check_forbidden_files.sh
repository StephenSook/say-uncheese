#!/usr/bin/env bash
# Fail if any tracked or untracked-but-not-ignored file matches a forbidden SHA-256
# (the owner's private photo copies). Floors the number of files walked.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
cd "$root"
hashes="$(grep -v -E '^[[:space:]]*(#|$)' scripts/forbidden_hashes.txt || true)"
nhash="$(printf '%s\n' "$hashes" | grep -c . || true)"
[ "$nhash" -ge 1 ] || { echo "check_forbidden_files: no hashes loaded" >&2; exit 1; }
walked=0; bad=0
while IFS= read -r -d '' f; do
  [ -f "$f" ] || continue
  walked=$((walked + 1))
  h="$(shasum -a 256 "$f" 2>/dev/null | awk '{print $1}' || sha256sum "$f" | awk '{print $1}')"
  if printf '%s\n' "$hashes" | grep -q -x "$h"; then
    echo "check_forbidden_files: private file committed: $f (remove it and purge history)" >&2; bad=1
  fi
done < <(git ls-files -z --cached --others --exclude-standard)
[ "$walked" -ge 3 ] || { echo "check_forbidden_files: walked only $walked files (want at least 3)" >&2; exit 1; }
[ "$bad" -eq 0 ] || exit 1
echo "check_forbidden_files: OK, $walked files walked, $nhash hashes checked"
