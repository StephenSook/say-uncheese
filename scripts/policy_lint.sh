#!/usr/bin/env bash
# Lint every OpenShell policy file. Usage: bash scripts/policy_lint.sh [DIR]
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
py="${PYTHON:-$root/.venv/bin/python}"
[ -x "$py" ] || py="python3"
exec "$py" -I "$root/scripts/policy_lint.py" "${1:-$root/policy}"
