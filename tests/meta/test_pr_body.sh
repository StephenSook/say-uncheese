#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
shape="$root/scripts/check_commit_shape.sh"
verify="$root/scripts/verify_commit.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cases=0

expect() {
  local want="$1" reason="$2" output code=0
  shift 2
  output=$("$@" 2>&1) || code=$?
  if [[ "$code" != "$want" || "$output" != *"$reason"* || "$output" == *$'\n'* ]]; then
    echo "FAIL: $* expected exit $want and '$reason', got $code '$output'" >&2
    exit 1
  fi
  cases=$((cases + 1))
}

printf 'Check the saved run\n\nA short body.\n' > "$tmp/message"
expect 0 "" bash "$shape" "$tmp/message"
printf -v limit '%0100d' 1
expect 0 "" bash "$shape" <<< "$limit"
expect 1 "100" bash "$shape" <<< "${limit}x"
printf 'Subject\n\n%sx\n' "$limit" > "$tmp/message"
expect 0 "" bash "$shape" "$tmp/message"
printf 'Note: co-authored-by\n' >> "$tmp/message"
expect 1 "co-authored-by" bash "$shape" "$tmp/message"
expect 1 "Co-authored-by" bash "$shape" <<< $'Subject\n\nCo-authored-by: Example'
expect 1 "Generated with" bash "$shape" <<< $'Subject\n\nGenerated with a tool'
expect 1 "CLAUDE-SESSION" bash "$shape" <<< $'Subject\nReference: CLAUDE-SESSION'
expect 1 "🤖" bash "$shape" <<< 'Subject 🤖'

cd "$tmp"
git init -q -b main
git config user.name test
git config user.email test@example.invalid
printf '%s\n' 'new [value]' 'new [value]' > 'saved file'
git add 'saved file'
git -c commit.gpgsign=false commit -qm 'Save the new value'
printf '%s\n' 'old value' > 'saved file'
expect 0 "" bash "$verify" HEAD 'saved file' 'new [value]' 'old value'
expect 1 "want-1" bash "$verify" HEAD 'saved file' 'new .*' 'old value'
expect 1 "want-0" bash "$verify" HEAD 'saved file' 'new' '[value]'
expect 1 "git show" bash "$verify" HEAD missing 'new' 'old'
echo "PASS: $cases commit checks"
