#!/usr/bin/env bash
# Run during an exclusive workshop window. Leave all services running.
set -euo pipefail
umask 077
if [[ $# -lt 1 || $# -gt 3 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Usage: bash deploy/run_takeback.sh VM [first [last] | recover]" >&2
  exit 2
fi
vm=$1
first=${2:-1}
last=${3:-30}
recover=false
if [[ $first == recover && $# == 2 ]]; then
  recover=true
  first=1
fi
[[ $first =~ ^([1-9]|[12][0-9]|30)$ && $last =~ ^([1-9]|[12][0-9]|30)$ ]] || exit 2
(( first <= last )) || exit 2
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
           ":(exclude)evidence/takeback"):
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

takeback_job() {
cat <<'JOB'
set -euo pipefail
umask 077
stage=$1
stamp=$2
expected=$3
number=$4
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

as_worker() {
  systemd-run --quiet --wait --pipe --collect "${properties[@]}" -- \
    "$python" -B "$@" </dev/null >/dev/null
}

# Only the root shell under flock writes these files. Keep the work path
# before launch so losing SSH cannot make the number available again.
read -r plan _ < eval/PREREG.sha256
[[ $plan =~ ^[0-9a-f]{64}$ ]] || exit 4
state=/var/lib/say-uncheese-takeback/$plan
mkdir -p "$state"
previous=0
if [[ -f $state/last ]]; then read -r previous < "$state/last"; fi
[[ $previous =~ ^([0-9]|[12][0-9]|30)$ ]] || exit 4
entry=$state/$number
status=0
if [[ $stamp == recover ]]; then
  read -r stamp work < "$entry"
  active=$(systemctl list-units --no-legend --plain "su-takeback-$stamp.service")
  [[ -z $active ]] || { echo "Visit is still running" >&2; exit 4; }
  [[ -f $work/attempt.json ]] || { echo "No confirmed start for this visit" >&2; exit 4; }
  if [[ ! -f $work/public/$stamp/attempts.jsonl ]]; then
    as_worker -m eval.run_takeback recover "$work" "$stamp" "$number"
  fi
else
  if (( number != previous + 1 )) || [[ -e $entry ]]; then
    echo "VM refuses attempt $number. Use recover to copy the missing visit first." >&2
    exit 4
  fi
  worker=say-uncheese-worker.service
  api=say-uncheese-api.service
  for unit in "$worker" "$api" say-uncheese-picture.service say-uncheese-background.service; do
    systemctl is-active --quiet "$unit"
    pid=$(systemctl show -p MainPID --value "$unit")
    [[ "$pid" =~ ^[1-9][0-9]*$ && $(readlink -f "/proc/$pid/cwd") == "$(pwd -P)" ]] || exit 1
  done
  as_worker -c 'from eval.run_takeback import wait_idle; wait_idle()'
  work=$(sudo -u "$user" mktemp -d /opt/say-uncheese/state/gw/su-takeback.XXXXXXXXXX)
  sudo -u "$user" touch "$work/background"
  printf '%s %s\n' "$stamp" "$work" > "$entry"
  properties+=("--unit=su-takeback-$stamp.service")
  as_worker -m eval.run_takeback run "$work" "$stamp" "$number" || status=$?
  if (( status == 3 )) && [[ ! -e $work/attempt.json ]]; then
    rm "$entry"
    sudo -u "$user" rm -rf -- "${work:?}"
    exit 3
  fi
  [[ -f $work/attempt.json ]] || exit 4
fi
if (( number == previous + 1 )); then
  echo "$number" > "$state/last.new"
  mv "$state/last.new" "$state/last"
fi
[[ -f $work/public/$stamp/attempts.jsonl ]] || exit 4
sudo -u "$SUDO_USER" mkdir -m 700 "$stage"
sudo -u "$user" tar -C "$work/public" -cf - "$stamp" |
  { sudo -u "$SUDO_USER" tar -C "$stage" -xf - && cat >/dev/null; }
exit "$status"
JOB
}

root=evidence/takeback
mkdir -p "$root" .run
next_attempt() {
  python3 -I -B - "$(git rev-parse HEAD)" <<'PY'
import sys
sys.path.insert(0, ".")
from eval.run_takeback import DEFAULT, cases, totals
cases()
if not any(DEFAULT.iterdir()):
    print(1)
else:
    result = totals(DEFAULT)
    if result["build"] != sys.argv[1]:
        raise SystemExit("Release changed")
    if result["stopped"]:
        raise SystemExit("The experiment stopped")
    print(result["attempts"]+1)
PY
}
next=$(next_attempt)
if $recover; then
  (( next <= last )) || exit 2
  last=$next
fi
if (( next > 1 )); then python3 -I -B eval/run_takeback.py --check; fi
(( first <= next )) || { echo "Cannot skip an attempt" >&2; exit 2; }
for (( number=next; number<=last; number++ )); do
  stamp=$(python3 -I -B -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))')
  suffix=$(openssl rand -hex 16)
  [[ "$suffix" =~ ^[0-9a-f]{32}$ && "$expected" =~ ^[0-9a-f]{64}$ ]] || exit 1
  stage=/tmp/su-takeback-$suffix
  if $recover; then stamp=recover; fi
  status=0
  gcloud compute ssh "${iap[@]}" "$vm" \
    --command "sudo flock -n /run/say-uncheese.lock bash -s -- $stage $stamp $expected $number" \
    <<<"$(declare -f fingerprint)
{
$(takeback_job)
} </dev/null" || status=$?
  if (( status == 3 )); then exit 3; fi
  copy=".run/${stage##*/}"
  if (( status > 2 )) || ! gcloud compute scp "${iap[@]}" --recurse "$vm:$stage" .run; then
    echo "For a lost visit run bash deploy/run_takeback.sh $vm recover" >&2
    exit 1
  fi
  folders=("$copy"/*)
  stamp=${folders[0]##*/}
  [[ ${#folders[@]} == 1 && $stamp =~ ^[0-9]{8}T[0-9]{6}\.[0-9]{6}Z$ &&
     -s $copy/$stamp/attempts.jsonl && ! -e $root/$stamp ]] ||
    { echo "No copy. For a lost visit run bash deploy/run_takeback.sh $vm recover" >&2; exit 1; }
  mv "$copy/$stamp" "$root/"
  rmdir "$copy"
  python3 -I -B eval/run_takeback.py --summary
  python3 -I -B eval/run_takeback.py --check
  gcloud compute ssh "${iap[@]}" "$vm" --command "rm -rf -- $stage" </dev/null ||
    echo "Remote copy remains in $stage" >&2
  if $recover; then exit 0; fi
  # An ordinary failed visit consumes its number. Fatal stops also have a log.
  if (( status > 1 )); then exit "$status"; fi
  next=$(next_attempt)
  (( next == number + 1 )) || exit 1
done
