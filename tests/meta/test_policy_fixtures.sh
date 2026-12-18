#!/usr/bin/env bash
# Exercise both policy scripts with an offline prover and failing fixture tools.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)" || exit 1
trap 'rm -rf "$work"' EXIT
export OPENSHELL_PREFIX="$work" TMPDIR="$work/tmp"
mkdir "$work/bin" "$TMPDIR"

cat > "$work/bin/openshell-prover" <<'PROVER'
#!/usr/bin/env bash
set -eu
case "$2" in
  */helper.base.yaml|*/reference.yaml) echo "result: within_boundary"; exit 0 ;;
esac
host="$(awk '/- host:/ { print $3 }' "$2")"
path="$(awk '$1 == "path:" { print $2 }' "$2")"
echo "$host $path" >> "$OPENSHELL_PREFIX/seen"
case "${WRONG:-}" in
  host) host=backgrounds.34-139-149-224.sslip.io ;;
  path) path=/health ;;
esac
echo "result: exceeds_boundary"
echo "counterexample: network host=$host:443 protocol=rest method=GET path=$path"
exit 1
PROVER
chmod +x "$work/bin/openshell-prover"

# Return a usable path even on failure so a broken script stays inside the test.
for tool in mktemp sed cp python3; do
  cat > "$work/bin/$tool" <<'TOOL'
#!/usr/bin/env bash
tool=${0##*/}
export PATH="$ORIGINAL_PATH"
if [ "$tool" = mktemp ]; then echo mktemp >> "$OPENSHELL_PREFIX/allocations"; fi
if [ "$tool" != "${BROKEN:-}" ]; then exec "$tool" "$@"; fi
# Only fail the inline fixture writer, never the lint itself.
if [[ "$tool" = python3 && " $* " != *" - "* ]]; then exec "$tool" "$@"; fi
# A failing mktemp creates nothing (macOS mktemp ignores TMPDIR, so a real call would leak).
if [ "$tool" != mktemp ]; then "$tool" "$@" || exit 1; fi
echo "$tool" >> "$OPENSHELL_PREFIX/failed"
exit 1
TOOL
  chmod +x "$work/bin/$tool"
done
export ORIGINAL_PATH="$PATH" PATH="$work/bin:$PATH"
cd "$root"
boundary=scripts/check_boundaries.sh
lint=tests/meta/test_policy_lint.sh
fails=0
check() {
  if "$@"; then echo "PASS $*"; else echo "FAIL $*"; fails=$((fails + 1)); fi
}

controls() {
  bash "$boundary" > "$work/log" || return 1
  grep -Fxq 'pictures.34-139-149-224.sslip.io /health' "$work/seen" &&
    grep -Fxq 'backgrounds.34-139-149-224.sslip.io /p/owner-photo' "$work/seen"
}
wrong_counterexample() {
  WRONG="$1" bash "$boundary" > "$work/log" && return 1
  grep -q '^FAIL ' "$work/log"
}
setup_failure() {
  : > "$work/failed"
  local tmp="$work/$1-${2##*/}"
  mkdir "$tmp" || return 1
  TMPDIR="$tmp" BROKEN="$1" bash "$2" > "$work/log" && return 1
  [ "$(cat "$work/failed")" = "$1" ] || return 1
  if [ "$1" != mktemp ]; then empty_dir "$tmp" || return 1; fi
  ! grep -q 'failure(s)' "$work/log"
}
empty_dir() {
  local leftovers
  leftovers="$(ls -A "$1")" || return 1
  [ -z "$leftovers" ]
}
cleanup() {
  : > "$work/allocations"
  bash "$lint" > "$work/log" || return 1
  empty_dir "$TMPDIR" && [ "$(cat "$work/allocations")" = mktemp ]
}

check controls
check wrong_counterexample host
check wrong_counterexample path
check cleanup
check setup_failure mktemp "$boundary"
check setup_failure sed "$boundary"
check setup_failure mktemp "$lint"
check setup_failure cp "$lint"
check setup_failure python3 "$lint"
echo "test_policy_fixtures: $fails failure(s)"
[ "$fails" -eq 0 ]
