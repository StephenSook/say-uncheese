#!/usr/bin/env bash
# Run MD02 on the deployed release. Keep private attempts on the worker.
set -euo pipefail
umask 077
if [[ $# != 1 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Usage: bash deploy/run_model.sh VM" >&2
  exit 2
fi
instance=$1
iap=(--project "${PROJECT:-say-uncheese-2026}" --zone "${ZONE:-us-east1-b}" --tunnel-through-iap)
cd "$(dirname "$0")/.."
stamp=$(python3 -I -B -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))')
suffix=$(openssl rand -hex 16)
[[ "$suffix" =~ ^[0-9a-f]{32}$ && "$stamp" =~ ^[0-9]{8}T[0-9]{6}\.[0-9]{6}Z$ ]] || exit 1
stage=/tmp/su-md02-$suffix
base=evidence/md02
mkdir -p "$base"
out=$base/$stamp
[[ ! -e "$out" && ! -L "$out" ]] || exit 1

status=0
gcloud compute ssh "${iap[@]}" "$instance" --command "bash -s -- $stage $stamp" <<'JOB' || status=$?
main() {
  set -euo pipefail
  umask 077
  stage=$1
  stamp=$2
  mkdir -m 700 "$stage"
  cd /opt/say-uncheese/app
  properties=()
  section=
  user=
  credential=
  picture=
  environment=
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      ''|'#'*|';'*) continue ;;
      '['*']') section=$line; continue ;;
    esac
    [[ "$section" == '[Service]' ]] || continue
    [[ "$line" =~ ^[A-Za-z][A-Za-z0-9]*= && "$line" != *\\ ]] || exit 1
    case "$line" in
      User=uncheese-gw) [[ -z "$user" ]] || exit 1; user=uncheese-gw ;;
      User=*) exit 1 ;;
      LoadCredential=requesty-api-key:/etc/say-uncheese/credentials/requesty-api-key)
        [[ -z "$credential" ]] || exit 1
        credential=yes ;;
      LoadCredential=picture.env:/etc/say-uncheese/picture.env)
        [[ -z "$picture" ]] || exit 1
        picture=yes ;;
      EnvironmentFile=/etc/say-uncheese/worker.env) environment=yes ;;
      Environment=SAY_UNCHEESE_ENVIRONMENT=live) ;;
      Type=*|Exec*=*|Restart=*|KillMode=*|Timeout*Sec=*|RuntimeDirectory*=*) continue ;;
      Environment*=*|*Credential*=*) continue ;;
    esac
    properties+=("--property=$line")
  done < deploy/systemd/say-uncheese-worker.service
  [[ -n "$user" && -n "$credential" && -n "$picture" && -n "$environment" ]] || exit 1

  out=$(sudo -u "$user" mktemp -d /tmp/su-md02.XXXXXXXXXX)
  status=0
  sudo systemd-run --wait --pipe --collect "${properties[@]}" -- \
    /opt/say-uncheese/venv/bin/python -I -B eval/run_model.py --smoke --runs 5 \
    --root "$out" --stamp "$stamp" || status=$?
  # Never copy raw logs, even if the job left extra files. Keep a partial
  # results file if the process stopped before writing the summary.
  if sudo -u "$user" tar -C "$out/$stamp" -cf - runs.jsonl summary.json |
    { tar -C "$stage" -xf - && cat >/dev/null; }; then
    sudo -u "$user" rm -rf -- "${out:?}"
  else
    echo "Incomplete MD02 report on worker in $out" >&2
    if [[ $status == 0 ]]; then status=1; fi
  fi
  exit "$status"
}
main "$@" </dev/null
JOB

copied=0
gcloud compute scp "${iap[@]}" --recurse "$instance:$stage" "$out" || copied=$?
if [[ "$copied" == 0 ]]; then
  if [[ -s "$out/runs.jsonl" && -s "$out/summary.json" ]]; then
    python3 -I -B eval/run_model.py --smoke --min-runs 5 --check --stamp "$stamp" || copied=$?
  else
    copied=1
  fi
fi
if [[ "$copied" == 0 ]]; then
  echo "Evidence in $out"
  gcloud compute ssh "${iap[@]}" "$instance" --command "rm -rf -- $stage" </dev/null ||
    echo "Could not remove $stage on worker" >&2
else
  echo "Check the MD02 transfer from $stage on worker" >&2
fi
if [[ "$status" != 0 ]]; then exit "$status"; fi
exit "$copied"
