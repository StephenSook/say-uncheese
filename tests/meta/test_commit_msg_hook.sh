#!/usr/bin/env bash
# Proves the commit-msg hook and the history check both go red on a planted trailer,
# and stay green on a clean message.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
git init -q -b main
git config user.email test@example.invalid
git config user.name test
install -m 0755 "$root/scripts/hooks/commit-msg" "$(git rev-parse --git-path hooks)/commit-msg"
git commit -q --allow-empty -m "clean message"
if git commit -q --allow-empty -m "bad" -m "Co-Authored-By: Someone <x@example.invalid>" 2>/dev/null; then
  echo "FAIL: hook accepted a co-author trailer"; exit 1
fi
if git commit -q --allow-empty -m "bad" -m "Generated with a tool" 2>/dev/null; then
  echo "FAIL: hook accepted a Generated with line"; exit 1
fi
bash "$root/scripts/check_trailers.sh" HEAD >/dev/null || { echo "FAIL: clean history reported red"; exit 1; }
git commit -q --allow-empty --no-verify -m "planted" -m "Co-Authored-By: Someone <x@example.invalid>"
if bash "$root/scripts/check_trailers.sh" HEAD >/dev/null 2>&1; then
  echo "FAIL: history check missed a planted trailer"; exit 1
fi
echo "PASS: hook and history check both refuse trailers (want-0 and want-1 proven)"
