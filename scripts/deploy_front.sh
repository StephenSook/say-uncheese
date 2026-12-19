#!/usr/bin/env bash
# Publish the web front from this machine: Vercel (main site) and the Netlify mirror (DEV embed).
# It uses the vercel and netlify CLIs that are already signed in here. It creates no tokens and
# stores none. One build goes to both hosts; both must then serve the same SHA and build id.
# usage: scripts/deploy_front.sh [both|vercel|netlify] [--first-release]
set -euo pipefail
cd "$(dirname "$0")/.."
fail() { echo "deploy_front: $*" >&2; exit 1; }

target=""
first=no
for arg in "$@"; do
  case "$arg" in
    --first-release) first=yes ;;
    both|vercel|netlify) [ -z "$target" ] || fail "choose one target"; target=$arg ;;
    *) fail "usage: $0 [both|vercel|netlify] [--first-release]" ;;
  esac
done
target="${target:-both}"

umask 077
tmp=$(cd "${TMPDIR:-/tmp}" && pwd -P)
lock="$HOME/.cache/say-uncheese/front.lock"
work=""
release_lock() {
  python3 -B -I - "$lock" "$$" "$1" "$work" <<'PY'
import fcntl, os, shlex, shutil, sys, time
from pathlib import Path

path, ours, action, work = sys.argv[1:]
lock = Path(path)
pid = lock / "pid"
owner = "unknown"

def refuse(reason):
    directory = shlex.quote(path)
    clear = f"rm -f -- {directory}/pid && rmdir -- {directory}"
    if lock.is_symlink():
        clear = f"unlink {directory}"
    sys.exit(f"deploy_front: {reason}: {lock} (owner PID {owner}). "
             f"Only if stale, run: {clear}")

if action == "release" and work:
    shutil.rmtree(work, ignore_errors=True)
try:
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The parent stays in place even when a crash left no pid file.
    guard = os.open(lock.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fcntl.flock(guard, fcntl.LOCK_EX)
    if lock.is_symlink() or pid.is_symlink() or (pid.exists() and not pid.is_file()):
        refuse("Unsafe release lock")
    if lock.exists():
        try:
            raw = pid.read_text().strip()
        except FileNotFoundError:
            raw = ""
        if raw:
            if not raw.isascii() or not raw.isdecimal() or int(raw) <= 0:
                refuse("Invalid release lock")
            owner = raw
        if action == "release":
            if owner != ours:
                refuse("Release lock changed")
            pid.unlink()
            lock.rmdir()
            sys.exit(0)
        if raw:
            try:
                os.kill(int(owner), 0)
            except ProcessLookupError:
                pass
            else:
                refuse("Another release holds the lock")
        elif time.time() - lock.stat().st_mtime <= 60:
            refuse("Release lock may still be starting")
        pid.unlink(missing_ok=True)
        lock.rmdir()
    if action == "acquire":
        lock.mkdir(mode=0o700)
        pid.write_text(ours)
except (OSError, ValueError, OverflowError):
    refuse("Cannot update release lock")
PY
}

release_lock acquire
cleanup() { release_lock release; }
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
work=$(mktemp -d "$tmp/front.XXXXXXXX")

# Keep raw responses and diagnostics private, including on failure.
cli() {
  "$@" 2>"$work/error" || { echo "deploy_front: $1 $2 failed" >&2; return 1; }
}

cli git fetch -q origin main
sha=$(git rev-parse HEAD)
git merge-base --is-ancestor "$sha" FETCH_HEAD || fail "HEAD $sha is not on fetched main"
mkdir "$work/src"
git archive "$sha" | tar -x -C "$work/src"
cd "$work/src"

cli vercel --version >"$work/vercel.version"
cli netlify --version >"$work/netlify.version"
python3 -B -I - "$work" <<'PY'
import re, sys
from pathlib import Path

pins = dict(line.split("=", 1) for line in Path("versions.lock").read_text().splitlines())
for name, pin, prefix in [("vercel", "vercel", r"(?:Vercel CLI )?"),
                          ("netlify", "netlify-cli", "netlify-cli/")]:
    version = (Path(sys.argv[1]) / (name + ".version")).read_text().strip()
    suffix = r"(?:[ \t]+[^\n]+)?" if name == "netlify" else ""
    if not re.fullmatch(prefix + re.escape(pins[pin]) + suffix, version):
        sys.exit(f"Expected {name} CLI {pins[pin]}")
PY

setting() { python3 -B -I -c 'import sys, tomllib; print(tomllib.load(open("deploy/front.toml", "rb"))[sys.argv[1]])' "$1"; }
api=$(setting api_origin); team=$(setting vercel_team); project=$(setting vercel_project)
main_url=$(setting vercel_url); mirror_url=$(setting netlify_url); site_name=$(setting netlify_site); cap=$(setting monthly_cap)
python3 -B -I scripts/gen_front_config.py --check

# Build once, stamped with the release SHA.
mkdir -m 700 "$work/home" "$work/home/npm-cache"
build_env=(env -i PATH="$PATH" HOME="$work/home" npm_config_cache="$work/home/npm-cache"
           VITE_SAY_UNCHEESE_API_ORIGIN="$api" SAY_UNCHEESE_BUILD_SHA="$sha")
(
  cd web
  cli "${build_env[@]}" npm ci --no-audit --no-fund >/dev/null
  cli "${build_env[@]}" npm run build >/dev/null
)
python3 -B -I -c 'import json, re, sys; d = json.load(open("web/dist/front.json")); sys.exit(not (d["sha"] == sys.argv[1] and re.fullmatch(r"[A-Za-z0-9._-]+", d["build"])))' "$sha" \
  || fail "web/dist/front.json does not name $sha"

python3 -B -I scripts/check_front.py --write-manifest

# A single-host repair reuses the healthy host's release id after matching the files.
if [ "$target" != both ]; then
  healthy=$([ "$target" = vercel ] && echo "$mirror_url" || echo "$main_url")
  python3 -B -I scripts/check_front.py "$healthy" --sha "$sha" --repair web/dist
fi
build=$(python3 -B -I -c 'import json; print(json.load(open("web/dist/front.json"))["build"])')

# Only an explicit null means a successful lookup found no prior deployment.
inspect_vercel() {
  cli vercel inspect "$1" --scope "$team" --json >"$work/inspect.json" || return 1
  python3 -B -I - "$work/inspect.json" "$1" "$main_url" <<'PY'
import json, sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_bytes())
alias = sys.argv[2] == sys.argv[3]
if data is None and alias:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit("Invalid Vercel deployment response")
for field in ("id", "uid"):
    value = data.get(field)
    if isinstance(value, str) and value.strip():
        break
else:
    sys.exit("Vercel inspect needs a non-empty deployment id or uid")
url = data.get("url")
if not isinstance(url, str) or not url.strip():
    sys.exit("Vercel inspect lacks a deployment url")
requested = sys.argv[2].removeprefix("https://").rstrip("/")
if not alias and url.removeprefix("https://").rstrip("/") != requested:
    sys.exit("Vercel inspect returned a different deployment URL")
print(value)
PY
}

get_site() {
  cli netlify api getSite --data "{\"site_id\":\"$site_name.netlify.app\"}" \
    >"$work/site.json" || return 1
  python3 -B -I - "$work/site.json" "$site_name" "$site_id" <<'PY'
import json, re, sys
from pathlib import Path

site = json.loads(Path(sys.argv[1]).read_bytes())
if site["name"] != sys.argv[2] or not re.fullmatch(r"[\w-]+", site["id"]):
    sys.exit("Unexpected Netlify site")
if sys.argv[3] and sys.argv[3] != site["id"]:
    sys.exit("Netlify site ID changed")
published = site["published_deploy"]
deployment = "" if published is None else published["id"]
if published is not None and not re.fullmatch(r"[\w-]+", deployment):
    sys.exit("Invalid Netlify published deploy id")
print(site["id"], deployment)
PY
}

require_prior() {
  if [ -z "$2" ]; then
    [ "$first" = yes ] || fail "$1 has no prior deployment. Use --first-release to proceed."
    echo "deploy_front: $1 has nothing to restore if this release fails" >&2
  fi
}

site_id=""
site=$(get_site)
read -r site_id old_netlify <<<"$site"
require_prior Netlify "$old_netlify"
if [ "$target" != vercel ]; then
  python3 -B -I scripts/netlify_deploy_budget.py --site-id "$site_id" \
    --month "$(date -u +%Y-%m)" --cap "$cap" || fail "cannot confirm room under the Netlify cap"
fi

if [ "$target" != netlify ]; then
  stage="$work/vercel"; mkdir -p "$stage/.vercel/output"
  (cd "$stage" && cli vercel link --yes --project "$project" --scope "$team" >/dev/null)
  cli vercel project inspect "$project" --scope "$team" --json >"$work/project.json"
  python3 -B -I - "$stage/.vercel/project.json" "$work/project.json" <<'PY'
import json, sys, tomllib
from pathlib import Path

config = tomllib.loads(Path("deploy/front.toml").read_text())
link, project = [json.loads(Path(path).read_bytes()) for path in sys.argv[1:]]
if not (link["orgId"] == config["vercel_org_id"]
        and link["projectId"] == project["id"] == config["vercel_project_id"]
        and project["name"] == config["vercel_project"]
        and project["owner"]["slug"] == config["vercel_team"]):
    sys.exit("Vercel link or project does not match the pinned project and team")
PY
  python3 -B -I scripts/gen_front_config.py --prebuilt "$stage/.vercel/output/config.json"
  cp -R web/dist "$stage/.vercel/output/static"
fi
old_vercel=$(inspect_vercel "$main_url")
require_prior Vercel "$old_vercel"

current_id() {
  local site
  if [ "$1" = Vercel ]; then
    inspect_vercel "$main_url"
  else
    site=$(get_site) || return 1
    echo "${site#* }"
  fi
}

rollback() {
  if [ "$1" = Vercel ]; then
    (cd "$stage" && cli vercel rollback "$2" --yes --scope "$team") >/dev/null
  else
    cli netlify api restoreSiteDeploy \
      --data "{\"site_id\":\"$site_id\",\"deploy_id\":\"$2\"}" >/dev/null
  fi
}

restore() {
  local host=$1 prior=$2 ours=$3 current reason
  if [ ! -f "$work/$host.receipt" ]; then
    reason="publish not attempted"
  elif [ -z "$prior" ]; then
    reason="no prior deployment"
  elif [ -z "$ours" ]; then
    reason="cannot identify this run's deployment"
  elif [ "$prior" = "$ours" ]; then
    reason="deployment unchanged"
  elif ! current=$(current_id "$host" 2>/dev/null); then
    reason="cannot confirm current deployment"
  elif [ "$current" != "$ours" ]; then
    reason="production moved to another deployment"
  else
    local note=""
    rollback "$host" "$prior" 2>/dev/null || note=" (restore command failed)"
    if current=$(current_id "$host" 2>/dev/null) && [ "$current" = "$prior" ]; then
      echo "deploy_front: $host restored and verified$note"
      return
    fi
    reason="could not verify previous deployment$note"
  fi
  echo "deploy_front: $host not restored ($reason)"
}

finish() {
  local status=$?
  trap - EXIT
  trap '' HUP INT TERM
  if [ "$status" -ne 0 ]; then
    restore Netlify "$old_netlify" "$new_netlify" >&2
    restore Vercel "$old_vercel" "$new_vercel" >&2
  fi
  cleanup
  exit "$status"
}

# Keep the receipt even on a nonzero exit. A publish may already have taken effect.
new_vercel=""
new_netlify=""
trap finish EXIT
if [ "$target" != netlify ]; then
  status=0
  (cd "$stage" && cli vercel deploy --prebuilt --prod --yes --scope "$team") \
    >"$work/Vercel.receipt" || status=$?
  url=$(<"$work/Vercel.receipt")
  [[ "$url" =~ ^https:\/\/[a-zA-Z0-9.-]+/?$ ]] && [ "${url%/}" != "$main_url" ] \
    || fail "expected a unique Vercel deployment URL"
  new_vercel=$(inspect_vercel "$url")
  [ "$status" = 0 ] || fail "Vercel deploy failed"
fi
if [ "$target" != vercel ]; then
  status=0
  cli netlify deploy --prod --no-build --dir web/dist --site "$site_id" --json \
    >"$work/Netlify.receipt" || status=$?
  [ -s "$work/Netlify.receipt" ] || fail "missing Netlify deployment receipt"
  new_netlify=$(python3 -B -I - "$work/Netlify.receipt" <<'PY'
import json, re, sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_bytes())
value = data.get("deploy_id")
if not isinstance(value, str) or not re.fullmatch(r"[\w-]+", value):
    sys.exit("Missing Netlify deploy_id")
print(value)
PY
  )
  [ "$status" = 0 ] || fail "Netlify deploy failed"
fi
python3 -B -I scripts/check_front.py "$main_url" "$mirror_url" --sha "$sha" --build "$build" \
  || fail "public check failed"
echo "deploy_front: $sha ($build) is live on $main_url and $mirror_url"
