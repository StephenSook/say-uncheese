#!/usr/bin/env bash
# SB01: after the freeze time a staged change to a frozen path stops the commit.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/repo/scripts/hooks/pre-commit.d"
cp "$root/scripts/hooks/pre-commit.d/10-freeze.sh" "$tmp/repo/scripts/hooks/pre-commit.d/"
hook="$tmp/repo/scripts/hooks/pre-commit.d/10-freeze.sh"
cd "$tmp/repo"
git init -q
unset SAY_UNCHEESE_FREEZE_REASON
freeze() {
  printf '# Freeze\n\nfreeze: %s\n\n- `services/`\n- `web/` except `web/tests/`\n- `netlify.toml`\n' "$1" > FREEZE.md
}
stage() {
  mkdir -p "$(dirname "$1")"
  echo x > "$1"
  git update-index --add "$1"
}
reset() { git rm -q --cached -r . > /dev/null 2>&1 || true; }
reject() {
  if bash "$hook" > "$tmp/out" 2>&1; then echo "accepted $1 after the freeze"; exit 1; fi
  grep -q "freeze:.*$1" "$tmp/out"
}
# No FREEZE.md: nothing is frozen.
stage services/app.py
bash "$hook"
reset
# A freeze in the past stops product paths, and only those.
freeze 2000-01-01T00:00Z
for path in services/app.py web/src/main.ts netlify.toml; do
  stage "$path"; reject "$path"; reset
done
for path in web/tests/a.spec.ts tests/meta/test_x.py docs/A.md CLAIMS.md servicesx/a.py; do
  stage "$path"; bash "$hook"; reset
done
# A written reason lets one change through and is printed.
stage services/app.py
SAY_UNCHEESE_FREEZE_REASON="claim fix" bash "$hook" > "$tmp/out"
grep -q "freeze: services/app.py allowed: claim fix" "$tmp/out"
# A blank reason is not a reason.
if SAY_UNCHEESE_FREEZE_REASON=" " bash "$hook" > /dev/null 2>&1; then echo "accepted a blank reason"; exit 1; fi
reset
# A freeze in the future stops nothing yet.
freeze 2999-01-01T00:00Z
stage services/app.py
bash "$hook"
reset
# A FREEZE.md without a readable time is a mistake, so the commit stops.
printf '# Freeze\n\nfreeze: soon\n' > FREEZE.md
stage services/app.py
if bash "$hook" > "$tmp/out" 2>&1; then echo "accepted an unreadable freeze time"; exit 1; fi
grep -q 'freeze: no readable time' "$tmp/out"
echo "freeze hook: ok"
