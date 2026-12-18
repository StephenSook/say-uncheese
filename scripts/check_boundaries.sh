#!/usr/bin/env bash
# Check our policies against the no-photo boundary with OpenShell's own prover.
# Want: the helper base and the reference policy are within the boundary, and a
# candidate that reaches the picture host exceeds it (the prover's positive control).
# Usage: OPENSHELL_PREFIX=<dir with bin/openshell-prover> bash scripts/check_boundaries.sh
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
prover="${OPENSHELL_PREFIX:-$HOME/.local/opt/openshell}/bin/openshell-prover"
[ -x "$prover" ] || { echo "check_boundaries: no prover at $prover" >&2; exit 1; }
boundary="$root/policy/boundary/no-photo.yaml"
fails=0

run() {  # run <label> <candidate> <want-exit> <want-result>
  out="$("$prover" check "$2" --boundary "$boundary" 2>&1)"
  got=$?
  if [ "$got" -eq "$3" ] && printf '%s\n' "$out" | grep -qx "result: $4"; then
    echo "PASS $1: $4"
  else
    echo "FAIL $1: want exit $3 and result $4, got exit $got"; printf '%s\n' "$out"; fails=$((fails + 1))
  fi
}

run "helper base" "$root/policy/helper.base.yaml" 0 within_boundary
run "reference" "$root/policy/reference.yaml" 0 within_boundary

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
sed -e 's/backgrounds\.34-139-149-224\.sslip\.io/pictures.34-139-149-224.sslip.io/' \
    -e 's#path: /health#path: /p/owner-photo#' "$root/policy/reference.yaml" > "$work/photo.yaml"
grep -q 'pictures\.' "$work/photo.yaml" || { echo "check_boundaries: control candidate not built" >&2; exit 1; }
run "picture-host candidate (control)" "$work/photo.yaml" 1 exceeds_boundary

echo "check_boundaries: $fails failure(s)"
[ "$fails" -eq 0 ]
