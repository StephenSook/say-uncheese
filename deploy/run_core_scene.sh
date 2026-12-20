#!/usr/bin/env bash
# Run during an exclusive workshop window. The two stacks share the intake port.
set -euo pipefail
umask 077
if [[ $# != 1 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Usage: bash deploy/run_core_scene.sh VM" >&2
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
           ":(exclude)evidence/core-scene"):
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
stage=/tmp/su-scene-$suffix
out=evidence/core-scene/$stamp
mkdir -p evidence/core-scene
mkdir "$out"
scene_job() {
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
  --property=LoadCredential=background.env:/etc/say-uncheese/background.env)

worker=say-uncheese-worker.service
api=say-uncheese-api.service
for unit in "$worker" "$api" say-uncheese-picture.service say-uncheese-background.service; do
  systemctl is-active --quiet "$unit"
  pid=$(systemctl show -p MainPID --value "$unit")
  [[ "$pid" =~ ^[1-9][0-9]*$ && $(readlink -f "/proc/$pid/cwd") == "$(pwd -P)" ]] || exit 1
done
sudo -u "$SUDO_USER" mkdir -m 700 "$stage"
work=$(sudo -u "$user" mktemp -d /tmp/su-core.XXXXXXXXXX)
restore=0
evidence=/opt/say-uncheese/state/gw/evidence
switch=$evidence/ready-room.off
started=0
wait_for_room() {
  # The worker removes the marker only after it releases the gateway.
  local end=$((SECONDS + 1800)) code
  while (( SECONDS < end )); do
    if sudo -u "$user" "$python" -I -B -c '
import json, sys
from pathlib import Path
for marker in Path(sys.argv[1]).glob("tmp*/teardown.json"):
    try:
        if json.loads(marker.read_bytes())["workshop"] == "":
            sys.exit(10)
    except FileNotFoundError:
        continue
' "$evidence"; then
      return 0
    else
      code=$?
      if (( code != 10 )); then return "$code"; fi
    fi
    sleep 1
  done
  echo "Ready room cleanup timed out" >&2
  return 1
}
phase() {
  systemd-run --quiet --wait --pipe --collect "${properties[@]}" -- \
    "$python" -B -m eval.run_core_scene "$1" "$work" "$stamp" </dev/null >/dev/null
}
restart() {
  local failed=0
  systemctl start "$worker" || failed=$?
  systemctl start "$api" || failed=$?
  systemctl is-active --quiet "$worker" || failed=$?
  systemctl is-active --quiet "$api" || failed=$?
  if (( !failed )); then restore=0; fi
  return "$failed"
}
cleanup() {
  local status=$? failed=0
  trap - EXIT
  trap '' HUP TERM INT
  set +e
  if (( restore )); then restart || failed=$?; fi
  if (( started && (status || failed) )); then phase abort; fi
  if sudo -u "$user" test -s "$work/background"; then
    sudo -u "$user" cat "$work/background" | sudo -u uncheese-background "$python" -B -c '
import sys
from services.background.server import BackgroundApp
origin = BackgroundApp("/opt/say-uncheese/state/background")
origin._path(sys.stdin.read().strip()).unlink(missing_ok=True)
' 2>/dev/null || failed=$?
  fi
  sudo -u "$user" tar -C "$work/public/$stamp" -cf - . |
    { sudo -u "$SUDO_USER" tar -C "$stage" -xf - && cat >/dev/null; } || failed=$?
  sudo -u "$user" rm -rf -- "${work:?}" || failed=$?
  sudo -u "$user" rm -f -- "$switch" || failed=$?
  if (( status )); then exit "$status"; fi
  exit "$failed"
}
trap cleanup EXIT
trap 'exit 1' HUP TERM INT
sudo -u "$user" touch "$switch"
wait_for_room
started=1
sudo -u uncheese-background "$python" -B -c '
import secrets
from eval.run_core_scene import BACKGROUND
from services.background.server import BackgroundApp
name = secrets.token_hex(16)
BackgroundApp("/opt/say-uncheese/state/background").put(name, BACKGROUND)
print(name)
' 2>/dev/null | sudo -u "$user" tee "$work/background" >/dev/null
phase push
restore=1
systemctl stop "$api" "$worker"
phase withhold
restart
phase finish
JOB
}
# Keep the deployment lock until the worker and API have been restored.
status=0
gcloud compute ssh "${iap[@]}" "$vm" \
  --command "sudo flock -n /run/say-uncheese.lock bash -s -- $stage $stamp $expected" \
  <<<"$(declare -f fingerprint)
{
$(scene_job)
} </dev/null" || status=$?
copied=0
gcloud compute scp "${iap[@]}" --recurse "$vm:$stage" "$out" || copied=$?
if [[ $copied == 0 && -s "$out/${stage##*/}/attempts.jsonl" ]]; then
  mv "$out/${stage##*/}/"* "$out/"
  rmdir "$out/${stage##*/}"
  gcloud compute ssh "${iap[@]}" "$vm" --command "rm -rf -- $stage" </dev/null ||
    echo "Remote copy remains in $stage" >&2
  echo "python3 -I -B eval/core_scene.py --verify $out"
else
  echo "Evidence copy failed. Check $stage on the VM." >&2
  if (( !copied )); then copied=1; fi
fi
if (( status )); then exit "$status"; fi
if (( copied )); then exit "$copied"; fi
python3 -I -B eval/core_scene.py --verify "$out"
