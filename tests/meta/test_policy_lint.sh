#!/usr/bin/env bash
# Prove the policy lint passes the real policies and fails each planted defect.
set -uo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
lint="$root/scripts/policy_lint.sh"
fails=0

expect() {  # expect <want-exit> <label> <dir> [<text the output must contain>]
  out="$(bash "$lint" "$3" 2>&1)"
  got=$?
  if [ "$got" -ne "$1" ]; then
    echo "FAIL $2 (want exit $1, got $got)"; fails=$((fails + 1))
  elif [ -n "${4:-}" ] && ! printf '%s' "$out" | grep -qF -- "$4"; then
    echo "FAIL $2 (exit $got, but output lacks: $4)"; fails=$((fails + 1))
  else
    echo "PASS $2 (exit $got)"
  fi
}

expect 0 "real policies pass" "$root/policy"

plant() {  # plant <label> <old text> <new text> <expected message>; empty <old> appends
  d="$(mktemp -d)"
  cp -R "$root/policy/." "$d/"
  python3 -I - "$d/reference.yaml" "$2" "$3" <<'PY'
import sys
from pathlib import Path
p, old, new = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
s = p.read_text()
out = s + new if old == "" else s.replace(old, new)
assert out != s, "plant changed nothing"
p.write_text(out)
PY
  expect 1 "$1" "$d" "$4"
}

nl=$'\n'
plant "audit-mode rule" "enforcement: enforce" "enforcement: audit" "enforcement is audit"
plant "missing enforcement (default audit)" "        enforcement: enforce${nl}" "" "OpenShell default: audit"
plant "best_effort Landlock" "hard_requirement" "best_effort" "'best_effort'; set hard_requirement"
plant "template reference" "" "workload_template: stored${nl}" "template reference"
plant "placeholder value" "path: /health" "path: \"/{{ asset }}\"" "placeholder in a value"
plant "wildcard host" "host: backgrounds.34-139-149-224.sslip.io" "host: \"*.sslip.io\"" "must be one literal name"
plant "wildcard path outside boundary/" "path: /health" "path: /b/*" "wildcard path only allowed in boundary/"
plant "non-GET method" "method: GET" "method: POST" "method must be GET"
plant "root process" 'run_as_user: "1000"' 'run_as_user: "0"' "run as a non-root id"
plant "L4 rule" "protocol: rest" "protocol: tcp" "protocol must be rest"

empty="$(mktemp -d)"
expect 1 "empty directory is not a pass" "$empty" "want at least 3"

echo "test_policy_lint: $fails failure(s)"
[ "$fails" -eq 0 ]
