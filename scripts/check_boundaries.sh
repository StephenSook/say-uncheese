#!/usr/bin/env bash
# Check our policies against the no-photo boundary with OpenShell's own prover.
# The base and reference must pass. Change only the host or only the path
# and require the prover to name the rejected request in each case.
# Usage: OPENSHELL_PREFIX=<dir with bin/openshell-prover> bash scripts/check_boundaries.sh
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
prover="${OPENSHELL_PREFIX:-$HOME/.local/opt/openshell}/bin/openshell-prover"
[ -x "$prover" ] || { echo "check_boundaries: no prover at $prover" >&2; exit 1; }
boundary="$root/policy/boundary/no-photo.yaml"
reference="$root/policy/reference.yaml"
work="$(mktemp -d)" || exit 1
trap 'rm -rf "$work"' EXIT
fails=0

counterexample() {
  local line
  while IFS= read -r line; do
    if [[ "$line" == "counterexample: network "* && " $line " == *" host=$1:443 "* &&
          " $line " == *" method=GET "* && " $line " == *" path=$2 "* ]]; then
      return 0
    fi
  done
  return 1
}

run() {  # run <label> <candidate> <want-exit> <want-result> [<host> <path>]
  out="$("$prover" check "$2" --boundary "$boundary" 2>&1)"
  got=$?
  if [ "$got" -ne "$3" ] || ! grep -Fxq "result: $4" <<< "$out"; then
    echo "FAIL $1: want exit $3 and result $4, got exit $got"; printf '%s\n' "$out"; fails=$((fails + 1))
  elif [ "$4" = exceeds_boundary ] && ! counterexample "$5" "$6" <<< "$out"; then
    echo "FAIL $1: missing counterexample for GET $5:443$6"
    printf '%s\n' "$out"
    fails=$((fails + 1))
  else
    echo "PASS $1: $4"
  fi
}

run "helper base" "$root/policy/helper.base.yaml" 0 within_boundary
run "reference" "$reference" 0 within_boundary

pictures=pictures.34-139-149-224.sslip.io
backgrounds=backgrounds.34-139-149-224.sslip.io
sed 's/host: backgrounds\./host: pictures./' "$reference" > "$work/host.yaml" || exit 1
sed 's#path: /health$#path: /p/owner-photo#' "$reference" > "$work/path.yaml" || exit 1
if ! grep -Fq "host: $pictures" "$work/host.yaml" || ! grep -Fq 'path: /health' "$work/host.yaml" ||
   ! grep -Fq "host: $backgrounds" "$work/path.yaml" || ! grep -Fq 'path: /p/owner-photo' "$work/path.yaml"; then
  echo "check_boundaries: control candidate not built" >&2
  exit 1
fi
run "picture-host candidate (control)" "$work/host.yaml" 1 exceeds_boundary "$pictures" /health
run "path candidate (control)" "$work/path.yaml" 1 exceeds_boundary "$backgrounds" /p/owner-photo

echo "check_boundaries: $fails failure(s)"
[ "$fails" -eq 0 ]
