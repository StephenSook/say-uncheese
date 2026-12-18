#!/usr/bin/env bash
# The pre-commit hook refuses a staged private string and an em dash in a doc,
# and allows a clean commit.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/repo/scripts/hooks"
cp "$root/scripts/check_private_leak.py" "$root/scripts/check_prose.py" "$tmp/repo/scripts/"
cp "$root/scripts/hooks/pre-commit" "$tmp/repo/scripts/hooks/"
printf '# test\nzeta private\neta\ntheta\niota\nkappa\n' > "$tmp/deny.txt"
export SAY_UNCHEESE_DENY="$tmp/deny.txt"
cd "$tmp/repo"
git init -q -b main
git config user.email test@example.invalid; git config user.name test
install -m 0755 scripts/hooks/pre-commit "$(git rev-parse --git-path hooks)/pre-commit"
for i in 1 2 3; do echo "clean $i" > "f$i.md"; done
git add f1.md f2.md f3.md scripts
git commit -q -m "clean" || { echo "FAIL: clean commit refused"; exit 1; }
echo "notes on Zeta Private" > leak.md; git add leak.md
if git commit -q -m "leak" 2>/dev/null; then echo "FAIL: private string committed"; exit 1; fi
git reset -q leak.md; rm leak.md
printf 'A pause \xe2\x80\x94 then more.\n' > dash.md; git add dash.md
if git commit -q -m "dash" 2>/dev/null; then echo "FAIL: em dash committed"; exit 1; fi
echo "PASS: pre-commit refuses a private string and an em dash, allows clean commits"
