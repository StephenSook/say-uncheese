#!/usr/bin/env bash
# OC08: check the OpenClaw plugin package the way ClawHub will before we publish it.
#
#   1. package.json declares the OpenClaw version the worker pins (deploy/provision.sh).
#   2. The pinned ClawHub CLI's Plugin Inspector passes with no breakage, warning or issue.
#   3. A publish dry run names this package, this repo, this commit and real files.
#   4. NVIDIA SkillSpector (pinned, offline rules only) finds every skill and the plugin
#      complete and SAFE, nothing HIGH or CRITICAL, and every finding left is triaged in
#      reports/skillspector-triage.json. reports/skillspector.txt must match this run.
#
# Usage: bash scripts/plugin_package_check.sh [--write-report]
# Needs node with npx, and a Python that can install SkillSpector (3.12 or 3.13).
set -euo pipefail
cd "$(dirname "$0")/.."

CLAWHUB_VERSION=0.28.0
SKILLSPECTOR_COMMIT=507556b02a3025923859f9e6bc3b539d46ef8c4e # v2.14.0
PYTHON=${SKILLSPECTOR_PYTHON:-python3}
mode=--check
case "${1:-}" in
  "") ;;
  --write-report) mode=--write ;;
  *) echo "Usage: bash scripts/plugin_package_check.sh [--write-report]" >&2; exit 2 ;;
esac

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
check() { python3 -I scripts/plugin_package_check.py "$@"; }
openclaw=$(sed -n 's/^OPENCLAW_VERSION="\(.*\)"$/\1/p' deploy/provision.sh)
commit=$(git rev-parse HEAD)

check pin

clawhub=(npx --yes "clawhub@$CLAWHUB_VERSION")
"${clawhub[@]}" package validate openclaw/plugin --openclaw-version "$openclaw" \
  --out "$work/inspector" --json --no-input > "$work/validate.json"
check validate "$work/validate.json"

"${clawhub[@]}" package publish openclaw/plugin --dry-run --json --no-input \
  --family code-plugin --source-repo StephenSook/say-uncheese \
  --source-commit "$commit" --source-ref "$commit" --source-path openclaw/plugin \
  > "$work/dryrun.json"
check dryrun "$work/dryrun.json" --commit "$commit"

"$PYTHON" -m venv "$work/ss"
"$work/ss/bin/python" -m pip install --disable-pip-version-check -q \
  "git+https://github.com/NVIDIA/SkillSpector@$SKILLSPECTOR_COMMIT"
version=$("$work/ss/bin/skillspector" --version)
reports=()
for target in openclaw/skills/* openclaw/plugin; do
  [ -d "$target" ] || continue
  name=${target#openclaw/}
  out="$work/${name//\//-}.json"
  "$work/ss/bin/skillspector" scan "$target" --no-llm --format json --output "$out" > /dev/null
  reports+=("$name=$out")
done
[ "${#reports[@]}" -ge 4 ] || { echo "expected at least 3 skills and the plugin" >&2; exit 1; }
check skills "${reports[@]}" "$mode" \
  --header "$version (commit $SKILLSPECTOR_COMMIT), offline rules (--no-llm), on openclaw/skills/* and openclaw/plugin"
echo "plugin package check: all OK"
