#!/usr/bin/env bash
# Prove the policy lint passes the real policies and fails each planted defect.
set -uo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
lint="$root/scripts/policy_lint.sh"
work="$(mktemp -d)" || exit 1
trap 'rm -rf "$work"' EXIT
fixture=0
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
  plant_in reference.yaml "$@"
}

plant_in() {  # plant_in <file under policy/> <label> <old text> <new text> <expected message>
  local file="$1"
  shift
  fixture=$((fixture + 1))
  local d="$work/policy-$fixture"
  cp -R "$root/policy" "$d" || exit 1
  python3 -I -B - "$d/$file" "$2" "$3" <<'PY' || exit 1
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

plant_in reference.yaml "rule not a mapping" "          - allow:${nl}              method: GET${nl}              path: /health${nl}" \
  "          - [GET, /health]${nl}" "each rule must be"
plant_in reference.yaml "binary not a mapping" "      - path: /usr/bin/python3.12" "      - /usr/bin/python3.12" \
  "each binary must be"

plant_in reference.yaml "endpoint not a mapping" "      - host: " "      - just-a-string${nl}      - host: " \
  "unexpected policy shape"
plant_in reference.yaml "self-referencing alias" "" "extra: &a [*a]${nl}" "unexpected policy shape"
plant_in reference.yaml "landlock not a mapping" "" "landlock: [1]${nl}" "unexpected policy shape"
plant_in reference.yaml "rules not a list" "        rules:${nl}" "        rules: 7${nl}        old_rules:${nl}" \
  "unexpected policy shape"

# The card intake is the one leg allowed a POST and a wildcard path, and only exactly as written.
worker="/usr/local/libexec/say-uncheese/card-worker"
extra="          - allow:${nl}              method: DELETE${nl}              path: /intake/*${nl}"
plant_in helper.base.yaml "intake extra rule" "    binaries:${nl}      - path: $worker" \
  "${extra}    binaries:${nl}      - path: $worker" "intake rules must be exactly"
plant_in helper.base.yaml "intake other binary" "path: $worker" "path: /usr/bin/python3" \
  "intake binaries must be exactly"
plant_in helper.base.yaml "intake rules on another host" "host: host.openshell.internal" \
  "host: other.internal" "method must be GET"
plant_in helper.base.yaml "intake rules on another port" "port: 8091" "port: 8092" \
  "method must be GET"
# Odd shapes are refused by message, never by a crash.
plant_in helper.base.yaml "intake rule not a mapping" "          - allow:${nl}              method: GET${nl}              path: /intake/*/plan${nl}" \
  "          - [GET, /intake/*/plan]${nl}" "intake rules must be exactly"
plant_in helper.base.yaml "intake method not text" "              method: GET${nl}              path: /intake/*/plan" \
  "              method: 7${nl}              path: /intake/*/plan" "intake rules must be exactly"
plant_in helper.base.yaml "intake rule extra key" "          - allow:${nl}              method: POST" \
  "          - deny: {}${nl}            allow:${nl}              method: POST" "intake rules must be exactly"
plant_in helper.base.yaml "intake binary extra key" "      - path: $worker" \
  "      - path: $worker${nl}        sha256: abc" "intake binaries must be exactly"
plant_in helper.base.yaml "intake duplicate rule" "    binaries:${nl}      - path: $worker" \
  "          - allow:${nl}              method: POST${nl}              path: /intake/*${nl}    binaries:${nl}      - path: $worker" \
  "intake rules must be exactly"
plant_in boundary/no-photo.yaml "boundary intake extra rule" "    binaries:${nl}      - path: $worker" \
  "${extra}    binaries:${nl}      - path: $worker" "intake rules must be exactly"

empty="$work/empty"
mkdir "$empty" || exit 1
expect 1 "empty directory is not a pass" "$empty" "want at least 3"

echo "test_policy_lint: $fails failure(s)"
[ "$fails" -eq 0 ]
