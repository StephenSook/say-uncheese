#!/usr/bin/env bash
# Run an isolated model request check against the installed release.
set -euo pipefail
umask 077
if [[ $# != 1 || ! ${1:-} =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Usage: bash deploy/run_model_payload.sh VM" >&2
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
           ":(exclude)evidence/model-payload"):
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
stage=/tmp/su-payload-$suffix
out=evidence/model-payload/$stamp
payload_job() {
cat <<'JOB'
set -euo pipefail
umask 077
stage=$1
expected=$2
cd /opt/say-uncheese/app
[[ $(fingerprint remote) == "$expected" ]] || { echo "Release differs from checkout" >&2; exit 1; }

# Inherit the worker identity and credentials, without its socket or start commands.
properties=()
while IFS= read -r line; do
  case "$line" in
    User=uncheese-gw|Group=uncheese-gw|WorkingDirectory=*|EnvironmentFile=*|LoadCredential=*|\
    Environment=SAY_UNCHEESE_ENVIRONMENT=live|UMask=*|NoNewPrivileges=*|ProtectHome=*|ProtectSystem=*)
      properties+=("--property=$line") ;;
  esac
done < deploy/systemd/say-uncheese-worker.service
[[ " ${properties[*]} " == *" --property=User=uncheese-gw "* ]] || exit 1
work=$(mktemp -d /tmp/su-payload.XXXXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
systemd-run --quiet --wait --pipe --collect "${properties[@]}" \
  --property=PrivateTmp=yes --property=Environment=SAY_UNCHEESE_LIVE=1 \
  -- /opt/say-uncheese/venv/bin/python -B -m tests.live.test_model_payload \
  </dev/null >"$work/payload.json"
test -s "$work/payload.json"
sudo -u "$SUDO_USER" mkdir -m 700 "$stage"
sudo -u "$SUDO_USER" tee "$stage/payload.json" <"$work/payload.json" >/dev/null
JOB
}
gcloud compute ssh "${iap[@]}" "$vm" \
  --command "sudo flock -n /run/say-uncheese.lock bash -s -- $stage $expected" \
  <<<"$(declare -f fingerprint)
{
$(payload_job)
} </dev/null"
mkdir -p evidence/model-payload
mkdir "$out"
gcloud compute scp "${iap[@]}" "$vm:$stage/payload.json" "$out/payload.json"
python3 -I -B - "$out/payload.json" "$(git rev-parse HEAD)" <<'PY'
import json, sys
from pathlib import Path
rows = json.loads(Path(sys.argv[1]).read_bytes())
expected = ["pass", "image", "base64", "hex", "picture_digest"]
if ([r["verdict"] for r in rows] != expected or any(r["build_id"] != sys.argv[2] for r in rows)
        or any(r["method"] != "POST" or r["path"] != "/chat/completions" for r in rows)
        or any(len(r["tries"]) != r["upstream_calls"] for r in rows)
        or not rows[0]["tries"] or rows[0]["tries"][-1]["status"] != 200
        or rows[0]["upstream_calls"] < 1 or any(r["upstream_calls"] != 0 for r in rows[1:])):
    raise SystemExit("Unexpected model payload evidence.")
PY
gcloud compute ssh "${iap[@]}" "$vm" --command "rm -f -- $stage/payload.json && rmdir $stage" \
  </dev/null || echo "Remote copy remains in $stage" >&2
echo "$out/payload.json"
