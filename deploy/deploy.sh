#!/usr/bin/env bash
# Run from a clean checkout with VM_HOST set.
set -euo pipefail

instance=${INSTANCE:-su-worker}
iap=(--project "${PROJECT:-say-uncheese-2026}" --zone "${ZONE:-us-east1-b}" --tunnel-through-iap)

# Shared with rollback.sh. Only pass validated words to the remote shell.
worker() {
  local status=0
  gcloud compute ssh "${iap[@]}" "$instance" \
    --command "sudo -E flock -n -E 75 /run/say-uncheese.lock bash -s -- $*" <<'REMOTE' || status=$?
set -euo pipefail
prefix=/opt/say-uncheese
app=$prefix/app
good=$prefix/good
previous=$prefix/previous
releases=$prefix/releases

fail() { echo "worker: $*" >&2; exit 1; }

check_release() {
  local sha=${1##*/}
  [[ "$sha" =~ ^[0-9a-f]{40}$ && "$1" == "$releases/$sha" ]] || fail "invalid release $1"
  [[ ! -L "$1" && -f "$1/RELEASE" && "$(cat "$1/RELEASE")" == "$sha" ]] ||
    fail "bad release marker in $1"
}

swap() {
  ln -sfn "$1" "$prefix/.$2.new" || return 1
  mv -T "$prefix/.$2.new" "$prefix/$2" && return 0
  rm -f "$prefix/.$2.new"
  return 1
}

restore_link() {
  if [ -z "$1" ]; then
    rm -f "$prefix/$2"
  elif [ "$(readlink "$prefix/$2")" != "$1" ]; then
    swap "$1" "$2"
  fi
}

promote() {
  if [ "$1" = rollback ]; then
    swap "$release" good || return 1
    rm -f "$previous"
    return
  fi
  # A new good link needs a hostname. Keep an existing one until both swaps succeed.
  if [ ! -f "$release.host" ]; then
    mv -T "$stage.host" "$release.host" || return 1
  fi
  if [ "$old" != "$release" ]; then
    if [ -z "$old" ]; then
      rm -f "$previous" || return 1
    else
      swap "$old" previous || return 1
    fi
    swap "$release" good || return 1
  fi
  if [ -f "$stage.host" ]; then
    mv -T "$stage.host" "$release.host"
  fi
}

workshop_started=no
restart_workshop() {
  local attempt url="http://127.0.0.1:8080/status.json"
  workshop_started=yes
  systemctl restart say-uncheese-worker.service || return 1
  for attempt in {0..120}; do
    if test -S /run/say-uncheese/worker.sock && [[ ! -L /run/say-uncheese/worker.sock ]]; then
      break
    fi
    if [ "$attempt" = 120 ]; then
      echo "worker: worker.sock did not appear" >&2
      return 1
    fi
    sleep 1
  done
  systemctl restart say-uncheese-api.service || return 1
  for attempt in {1..20}; do
    if curl --noproxy '*' -fsS --max-time 2 "$url" |
        python3 -I -B -c 'import json,sys; sys.exit(type(json.load(sys.stdin)["workshops_open"]) is not int)' 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  echo "worker: API could not read workshop status" >&2
  return 1
}

activate() {
  local target=$1 sha=${1##*/} port url attempt served
  local dropin=/etc/systemd/system/say-uncheese-api.service.d
  swap "$target" app || return 1
  # Older provisioners restore a catch-all proxy. A running API keeps its credential.
  if [ -f "$dropin/owner.conf" ]; then
    systemctl stop say-uncheese-api.service || return 1
  fi
  rm -f "$dropin/owner.conf" || return 1
  if [ -d "$dropin" ] && [ -z "$(ls -A "$dropin")" ]; then
    rmdir "$dropin" || return 1
  fi
  systemctl daemon-reload || return 1
  VM_HOST="$2" SU_RELEASE_DIR="$target" bash "$target/deploy/provision.sh" </dev/null || return 1

  if [ -f "$target/deploy/systemd/say-uncheese-worker.service" ]; then
    restart_workshop || return 1
  elif [ -f /etc/systemd/system/say-uncheese-worker.service ]; then
    # Rollback to an origin-only release must retire the newer processes.
    systemctl disable --now say-uncheese-api.service say-uncheese-worker.service || return 1
  fi

  # A service can be active while the old process still answers.
  for port in 8090 8092; do
    url="http://127.0.0.1:$port/version"
    for attempt in {1..20}; do
      if served=$(curl --noproxy '*' -fsS --max-time 2 "$url") && [ "$served" = "$sha" ]; then
        break
      fi
      if [ "$attempt" -eq 20 ]; then
        echo "worker: $url did not serve $sha" >&2
        return 1
      fi
      sleep 1
    done
  done
  echo "Both origins serve $sha"
}

old=
old_previous=
legacy=
if [ -L "$previous" ]; then
  old_previous=$(readlink "$previous")
fi
if [ -L "$good" ]; then
  old=$(readlink "$good")
  check_release "$old"
  old_host=$(cat "$old.host")
fi

if [ "$1" = deploy ]; then
  sha=$2
  host=$3
  digest=$4
  release=$releases/$sha
  suffix=$5
  [[ "$suffix" =~ ^[0-9a-f]{32}$ ]] || fail "invalid upload suffix"
  upload=/tmp/su-src-$sha-$suffix.tar
  mkdir -p "$releases"
  stage=$(mktemp -d "$releases/.stage.XXXXXXXX")
  trap 'rm -rf "${stage:?}"; rm -f "$stage.tar" "$stage.host" "$upload"' EXIT
  # Verify a private copy before extracting anything as root.
  cp "$upload" "$stage.tar"
  printf '%s  %s\n' "$digest" "$stage.tar" | sha256sum -c - || fail "archive checksum failed"
  if [ ! -e "$release" ]; then
    tar -xf "$stage.tar" --strip-components=1 -C "$stage"
    [ -f "$stage/deploy/provision.sh" ] || fail "missing provision.sh"
    printf '%s\n' "$sha" > "$stage/RELEASE"
    chown -R root:root "$stage"
    chmod -R a=rX "$stage"
    mv -T "$stage" "$release"
  fi
  check_release "$release"
  # Save the hostname beside the read-only release for unattended recovery.
  printf '%s\n' "$host" > "$stage.host"
  if [ -L "$app" ]; then
    check_release "$(readlink "$app")"
  elif [ -e "$app" ]; then
    # The original copy has no SHA. Preserve it on the first migration.
    legacy=$prefix/app.before-releases
    [ ! -e "$legacy" ] && [ ! -L "$legacy" ] || fail "legacy backup already exists"
    mv -T "$app" "$legacy"
  fi
else
  [ -L "$previous" ] || fail "no previous release"
  release=$(readlink "$previous")
  check_release "$release"
  sha=${release##*/}
  host=$(cat "$release.host")
fi

error="$1 $sha failed"
history_ok=yes
if activate "$release" "$host"; then
  if promote "$1"; then
    exit 0
  fi
  error="$1 $sha promotion failed"
  restore_link "$old" good || history_ok=no
  restore_link "$old_previous" previous || history_ok=no
fi

if [ -n "$old" ]; then
  if activate "$old" "$old_host" && [ "$history_ok" = yes ]; then
    fail "$error, reverted to ${old##*/}"
  fi
  fail "$error, REVERT FAILED for ${old##*/}"
fi

# There is no verified release yet. Only restore a directory moved by this run.
if [ "$workshop_started" = yes ]; then
  systemctl disable --now say-uncheese-api.service say-uncheese-worker.service ||
    fail "$error, REVERT FAILED stopping workshops"
fi
rm -f "$app" || fail "$error, REVERT FAILED removing app"
if [ -n "$legacy" ]; then
  mv -T "$legacy" "$app" || fail "$error, REVERT FAILED restoring legacy app"
  systemctl restart say-uncheese-picture.service say-uncheese-background.service ||
    fail "$error, REVERT FAILED restarting legacy services"
  error="$error, restored legacy app"
else
  error="$error, removed failed app link"
fi
[ "$history_ok" = yes ] || fail "$error, REVERT FAILED restoring history"
fail "$error"
REMOTE
  if [ "$status" -eq 75 ]; then
    echo "worker: another deploy holds the lock" >&2
  fi
  return "$status"
}

deploy() {
  [[ $# == 1 && ${1:-} =~ ^[0-9a-f]{4,40}$ ]] || { echo "Usage: deploy.sh <sha>" >&2; exit 1; }
  export GIT_NO_REPLACE_OBJECTS=1
  root=$(git rev-parse --show-toplevel)
  cd "$root"
  changes=$(git status --porcelain --untracked-files=normal)
  [ -z "$changes" ] || { echo "deploy: dirty tree" >&2; exit 1; }
  git fetch origin main || { echo "deploy: fetch origin main failed" >&2; exit 1; }
  sha=$(git rev-parse --verify "$1^{commit}")
  if [[ "$sha" != "$1"* ]] || ! git merge-base --is-ancestor "$sha" FETCH_HEAD; then
    echo "deploy: $1 must be an ancestor of origin/main" >&2
    exit 1
  fi
  [[ ${VM_HOST:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] || { echo "Set VM_HOST to a hostname" >&2; exit 1; }
  work=$(mktemp -d)
  trap 'rm -rf "${work:?}"' EXIT
  suffix=$(openssl rand -hex 16)
  [[ "$suffix" =~ ^[0-9a-f]{32}$ ]] || { echo "deploy: invalid upload suffix" >&2; exit 1; }
  name=su-src-$sha-$suffix.tar
  archive="$work/$name"
  git archive --format=tar --prefix="su-src-$sha/" "$sha" > "$archive"
  digest=$(shasum -a 256 < "$archive")
  if gcloud compute scp "${iap[@]}" "$archive" "$instance:/tmp/" &&
      worker deploy "$sha" "$VM_HOST" "${digest%% *}" "$suffix"; then
    return 0
  else
    status=$?
    # The remote trap cannot run if the upload or lock acquisition failed.
    gcloud compute ssh "${iap[@]}" "$instance" \
      --command "rm -f /tmp/$name" </dev/null ||
      echo "deploy: could not remove /tmp/$name" >&2
    return "$status"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  deploy "$@"
fi
