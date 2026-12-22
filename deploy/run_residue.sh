#!/usr/bin/env bash
# Exclusive worker window only. The two warm rooms use the configured model.
set -euo pipefail
umask 077
if [[ $# != 1 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Usage: bash deploy/run_residue.sh VM" >&2
  exit 2
fi
vm=$1
iap=(--project "${PROJECT:-say-uncheese-2026}" --zone "${ZONE:-us-east1-b}" --tunnel-through-iap)
cd "$(dirname "$0")/.."

# deploy.sh installs a read-only git archive with one extra RELEASE file.
# Compare paths, executable bits and bytes. Never supply a build to the recorder.
fingerprint() {
  python3 -I -B - "$1" <<'PY'
import hashlib, json, subprocess, sys
from pathlib import Path

def git(*args):
    return subprocess.check_output(["git", *args])

if sys.argv[1] == "local":
    if git("status", "--porcelain", "--untracked-files=normal", "--", ".",
           ":(exclude)evidence/residue"):
        raise SystemExit("Use a clean checkout")
    sha = git("rev-parse", "HEAD").decode().strip()
    paths = [Path(x.decode()) for x in git("ls-files", "-z").split(b"\0") if x]
else:
    sha = Path("RELEASE").read_text().strip()
    paths = [p for p in Path(".").rglob("*") if p != Path("RELEASE")
             and (p.is_symlink() or not p.is_dir())]
files = {}
for path in paths:
    if path.is_symlink() or not path.is_file():
        raise SystemExit("Unexpected release entry")
    files[str(path)] = [bool(path.stat().st_mode & 0o111), hashlib.sha256(path.read_bytes()).hexdigest()]
print(hashlib.sha256(json.dumps([sha, files], sort_keys=True).encode()).hexdigest())
PY
}
expected=$(fingerprint local)
stamp=$(python3 -I -B -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))')
suffix=$(openssl rand -hex 16)
[[ "$suffix" =~ ^[0-9a-f]{32}$ && "$expected" =~ ^[0-9a-f]{64}$ ]] || exit 1
stage=/tmp/su-residue-$suffix
out=evidence/residue/$stamp
mkdir -p evidence/residue
mkdir "$out"
residue_job() {
cat <<'JOB'
set -euo pipefail
umask 077
stage=$1
stamp=$2
expected=$3
cd /opt/say-uncheese/app
python=/opt/say-uncheese/venv/bin/python
[[ $(fingerprint remote) == "$expected" ]] || { echo "Release differs from checkout" >&2; exit 1; }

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
  esac
  properties+=("--property=$line")
done < deploy/systemd/say-uncheese-worker.service
[[ -n "$user" ]] || exit 1
properties+=(--property=EnvironmentFile=/etc/say-uncheese/worker.env
  --property=LoadCredential=picture.env:/etc/say-uncheese/picture.env
  --property=LoadCredential=requesty-api-key:/etc/say-uncheese/credentials/requesty-api-key
  --property=Environment=SAY_UNCHEESE_ENVIRONMENT=live
  --property=RuntimeMaxSec=7200)

worker=say-uncheese-worker.service
api=say-uncheese-api.service
for unit in "$worker" "$api" say-uncheese-picture.service say-uncheese-background.service; do
  systemctl is-active --quiet "$unit"
  pid=$(systemctl show -p MainPID --value "$unit")
  [[ "$pid" =~ ^[1-9][0-9]*$ && $(readlink -f "/proc/$pid/cwd") == "$(pwd -P)" ]] || exit 1
done
sudo -u "$SUDO_USER" mkdir -m 700 "$stage"

idle() {
  sudo -u uncheese-api "$python" -B -c '
from services.api.remote import RemoteWorkshops
if RemoteWorkshops("/run/say-uncheese/worker.sock").status()["workshops_open"] != 0:
    raise SystemExit("A visitor is still active")
'
}
idle
cleanup() {
  local status=$? failed=0
  trap - EXIT
  trap '' HUP TERM INT
  systemctl start "$worker" || failed=$?
  systemctl start "$api" || failed=$?
  systemctl is-active --quiet "$worker" || failed=$?
  systemctl is-active --quiet "$api" || failed=$?
  if (( failed )); then echo "Check worker and API restoration" >&2; exit "$failed"; fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP TERM INT
systemctl stop "$api"
idle
systemctl stop "$worker"
"$python" -B -m eval.run_residue systemd-run --quiet --wait --pipe --collect \
  "${properties[@]}" -- "$python" -B -m eval.run_residue worker |
  sudo -u "$SUDO_USER" tee "$stage/report.json" >/dev/null
JOB
}
status=0
gcloud compute ssh "${iap[@]}" "$vm" \
  --command "sudo flock -n /run/say-uncheese.lock bash -s -- $stage $stamp $expected" \
  <<<"$(declare -f fingerprint)
{
$(residue_job)
} </dev/null" || status=$?
if gcloud compute scp "${iap[@]}" "$vm:$stage/report.json" "$out/" &&
   [[ -s "$out/report.json" ]]; then
  gcloud compute ssh "${iap[@]}" "$vm" --command "rm -f -- $stage/report.json && rmdir $stage" </dev/null ||
    echo "Remote copy remains in $stage" >&2
else
  echo "Evidence copy failed. Check $stage on the VM." >&2
  exit 1
fi
if (( status )); then exit "$status"; fi
python3 -I -B - "$out/report.json" "$(git rev-parse HEAD)" <<'PY'
import json, sys
with open(sys.argv[1]) as source:
    report = json.load(source)
if report["release"] != sys.argv[2] or report["passed"] is not True:
    raise SystemExit("Residue check failed")
print(sys.argv[1])
PY
