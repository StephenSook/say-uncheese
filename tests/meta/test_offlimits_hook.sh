#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/repo/scripts"
cp -R "$root/scripts/hooks" "$tmp/repo/scripts/"
cp "$root/scripts/check_private_leak.py" "$tmp/repo/scripts/"
export SAY_UNCHEESE_DENY="$tmp/deny"
printf 'private-%s\n' a b c d e > "$SAY_UNCHEESE_DENY"
export OFFLIMITS="$tmp/list"
printf '#aAbBcC\n' > "$OFFLIMITS"
cd "$tmp/repo"
git init -q
hook=scripts/hooks/pre-commit
stage() {
  printf '%s\n' "$1" > sample.css
  git update-index --add sample.css
}
reject() {
  if bash "$hook" > "$tmp/out" 2>&1; then
    echo "accepted a staged match"
    exit 1
  fi
  grep -q 'offlimits:.*sample.css' "$tmp/out"
}
for value in '#aabbcc' '#AbC' 'RGB(170, 187, 204)' 'rgb(170 187 204)'; do
  stage "p { color: $value; }"
  echo clean > sample.css
  reject
done
stage '#abcdef'
echo '#abc' > sample.css
bash "$hook"
stage '#abc'
# A list that is set but missing is a mistake, so the commit stops.
export OFFLIMITS="$tmp/missing"
if bash "$hook" > "$tmp/out" 2>&1; then echo "passed with a missing list"; exit 1; fi
grep -q 'offlimits:.*no list at' "$tmp/out"
unset OFFLIMITS
bash "$hook" > "$tmp/out"
grep -q 'offlimits:.*did not run' "$tmp/out"
mkdir -p scripts/hooks/pre-commit.d
for n in 30 10 05; do
  printf '#!/usr/bin/env bash\necho %s >> order\nexit %s\n' "$n" "$((10#$n == 10))" > "scripts/hooks/pre-commit.d/$n"
  chmod +x "scripts/hooks/pre-commit.d/$n"
done
if bash "$hook"; then exit 1; fi
[[ "$(cat order)" == $'05\n10' ]]
# A hook that lost its executable bit must stop the commit, not be skipped.
rm scripts/hooks/pre-commit.d/30 scripts/hooks/pre-commit.d/10 scripts/hooks/pre-commit.d/05
printf '#!/usr/bin/env bash\nexit 0\n' > scripts/hooks/pre-commit.d/40
if bash "$hook" > "$tmp/out" 2>&1; then echo "skipped a hook that is not executable"; exit 1; fi
grep -q 'not executable' "$tmp/out"
echo "PASS: staged colours, missing lists, hook order and executable hooks"
