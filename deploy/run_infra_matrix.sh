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
# Both modes need the worker account and paths. Keep a local checkout outside
# protected home directories and set OPENSHELL_PREFIX to a visible installation.
matrix_job() {
  cat <<'JOB'
# This script arrives on stdin. Give every command in main an empty input.
main() {
  set -euo pipefail
  stage=$1
  mode=$2
  shift 2
  mkdir -m 700 "$stage"
  if [[ "$mode" == local ]]; then
    python="$(pwd)/.venv/bin/python"
    prefix=${OPENSHELL_PREFIX:-/opt/say-uncheese/openshell}
  else
    cd /opt/say-uncheese/app
    python=/opt/say-uncheese/venv/bin/python
    prefix=/opt/say-uncheese/openshell
  fi

  # Keep each assignment intact, including empty values and lists of paths.
  # Exclude the live worker's lifecycle, socket directory and credentials.
  properties=()
  section=
  user=
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      ''|'#'*|';'*) continue ;;
      '['*']') section=$line; continue ;;
    esac
    [[ "$section" == '[Service]' ]] || continue
    [[ "$line" =~ ^[A-Za-z][A-Za-z0-9]*= && "$line" != *\\ ]] || exit 1
    case "${line%%=*}" in
      Type|ExecStart*|ExecStop*|ExecReload|ExecCondition|Restart|KillMode|Timeout*Sec) continue ;;
      RuntimeDirectory*|Environment*|LoadCredential*|SetCredential*|ImportCredential) continue ;;
      User)
        [[ -z "$user" && "$line" == User=uncheese-gw ]] || exit 1
        user=${line#*=} ;;
      WorkingDirectory)
        if [[ "$mode" == local ]]; then line="WorkingDirectory=$(pwd)"; fi ;;
    esac
    properties+=("--property=$line")
  done < deploy/systemd/say-uncheese-worker.service
  [[ -n "$user" ]] || exit 1

  # Only the transient unit launch needs root. Stage evidence as the two users.
  out=$(sudo -u "$user" mktemp -d /tmp/su-matrix.XXXXXXXXXX)
  trap 'sudo -u "$user" rm -rf -- "${out:?}"' EXIT
  status=0
  sudo systemd-run --wait --pipe --collect "${properties[@]}" \
    --setenv="OPENSHELL_PREFIX=$prefix" -- \
    "$python" -B -m eval.infra_matrix --out "$out" "$@" >/dev/null || status=$?
  sudo -u "$user" tar -C "$out" -cf - . | { tar -C "$stage" -xf - && cat >/dev/null; }
  exit "$status"
}
main "$@" </dev/null
JOB
}
job=$(matrix_job)
status=0
if [[ "$instance" == local ]]; then
  bash -s -- "$out" local "$@" <<<"$job" || status=$?
else
  suffix=$(openssl rand -hex 16)
  [[ "$suffix" =~ ^[0-9a-f]{32}$ ]] || exit 1
  stage=/tmp/su-infra-$suffix
  gcloud compute ssh "${iap[@]}" "$instance" --command "bash -s -- $stage remote $*" \
    <<<"$job" || status=$?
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
