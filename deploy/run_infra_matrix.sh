#!/usr/bin/env bash
# Run the worker checks and keep the evidence even when a check fails.
set -euo pipefail
umask 077
if [[ $# -lt 1 || $# -gt 2 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ||
      ( $# == 2 && $2 != --with-guard ) ]]; then
  echo "Usage: bash deploy/run_infra_matrix.sh VM [--with-guard]" >&2
  exit 2
fi
instance=$1
shift
iap=(--project "${PROJECT:-say-uncheese-2026}" --zone "${ZONE:-us-east1-b}" --tunnel-through-iap)
cd "$(dirname "$0")/.."
stamp=$(python3 -I -B -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))')
base=.run/infra-matrix
out=$base/$stamp
mkdir -p "$base"
[[ ! -e "$out" && ! -L "$out" ]] || exit 1
status=0
if [[ "$instance" == local ]]; then
  .venv/bin/python -B -m eval.infra_matrix --out "$out" "$@" >/dev/null || status=$?
else
  suffix=$(openssl rand -hex 16)
  [[ "$suffix" =~ ^[0-9a-f]{32}$ ]] || exit 1
  stage=/tmp/su-infra-$suffix
  gcloud compute ssh "${iap[@]}" "$instance" --command "bash -s -- $stage $*" <<'REMOTE' || status=$?
# This script arrives on stdin. Give every command in main an empty input.
main() {
  set -euo pipefail
  stage=$1
  shift
  mkdir -m 700 "$stage"
  cd /opt/say-uncheese/app
  # The IAP login and the gateway user have separate private directories.
  out=$(sudo -u uncheese-gw mktemp -d)
  trap 'sudo -u uncheese-gw rm -rf -- "${out:?}"' EXIT
  status=0
  sudo -u uncheese-gw env OPENSHELL_PREFIX=/opt/say-uncheese/openshell \
    /opt/say-uncheese/venv/bin/python -B -m eval.infra_matrix --out "$out" "$@" >/dev/null || status=$?
  sudo -u uncheese-gw tar -C "$out" -cf - . | tar -C "$stage" -xf -
  exit "$status"
}
main "$@" </dev/null
REMOTE
  copied=0
  gcloud compute scp "${iap[@]}" --recurse "$instance:$stage" "$out" || copied=$?
  gcloud compute ssh "${iap[@]}" "$instance" --command "rm -rf -- $stage" </dev/null ||
    echo "Could not remove $stage on $instance" >&2
  if [[ "$copied" != 0 ]]; then
    echo "Evidence copy failed" >&2
    if [[ "$status" != 0 ]]; then exit "$status"; fi
    exit "$copied"
  fi
fi

if [[ ! -s "$out/summary.json" ]]; then
  echo "Missing or empty evidence in $out" >&2
  if [[ "$status" != 0 ]]; then exit "$status"; fi
  exit 1
fi
echo "Evidence in $out"
verified=0
python3 -I -B - "$out/summary.json" "$@" <<'PY' || verified=$?
import json
import sys

with open(sys.argv[1]) as stream:
    report = json.load(stream)
rows = report["rows"]
guarded = "--with-guard" in sys.argv[2:]
expected = {"pins", "gateway", "policy", "control_dir", "write_outside", "write_inside", "cleanup"}
if guarded:
    expected.add("bindings")
if report["with_guard"] is not guarded or set(rows) != expected:
    raise SystemExit("Evidence does not match the requested matrix")
for name, row in rows.items():
    print(row["status"], name, json.dumps(row["evidence"]))
if any(row["status"] != "PASS" for row in rows.values()):
    raise SystemExit(1)
PY
if [[ "$status" != 0 ]]; then exit "$status"; fi
exit "$verified"
