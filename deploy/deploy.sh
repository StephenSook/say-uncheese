#!/usr/bin/env bash
# Run from a clean checkout with an up-to-date origin/main and VM_HOST set.
set -euo pipefail

instance=${INSTANCE:-su-worker}
iap=(--project "${PROJECT:-say-uncheese-2026}" --zone "${ZONE:-us-east1-b}" --tunnel-through-iap)

# Shared with rollback.sh. Only pass validated words to the remote shell.
worker() {
  gcloud compute ssh "${iap[@]}" "$instance" \
    --command "sudo -E flock -n /run/say-uncheese.lock bash -s -- $*" <<'REMOTE'
set -euo pipefail
prefix=/opt/say-uncheese
app=$prefix/app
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
  ln -sfn "$1" "$prefix/.$2.new"
  mv -T "$prefix/.$2.new" "$prefix/$2"
}

if [ "$1" = deploy ]; then
  sha=$2
  host=$3
  digest=$4
  release=$releases/$sha
  upload=/tmp/su-src-$sha.tar
  mkdir -p "$releases"
  stage=$(mktemp -d "$releases/.stage.XXXXXXXX")
  trap 'rm -rf "${stage:?}"; rm -f "$stage.tar" "$upload"' EXIT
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
  if [ -L "$app" ]; then
    current=$(readlink "$app")
    check_release "$current"
    if [ "$current" != "$release" ]; then
      swap "$current" previous
    fi
  elif [ -e "$app" ]; then
    # The original copy has no SHA. Preserve it on the first migration.
    [ ! -e "$prefix/app.before-releases" ] || fail "legacy backup already exists"
    mv -T "$app" "$prefix/app.before-releases"
  fi
  swap "$release" app
  VM_HOST="$host" SU_RELEASE_DIR="$release" bash "$release/deploy/provision.sh" </dev/null
else
  [ -L "$previous" ] || fail "no previous release"
  release=$(readlink "$previous")
  check_release "$release"
  sha=${release##*/}
  swap "$release" app
  systemctl restart say-uncheese-picture.service say-uncheese-background.service
fi

# A service can be active while the old process still answers.
for port in 8090 8092; do
  url="http://127.0.0.1:$port/version"
  for attempt in {1..20}; do
    if served=$(curl --noproxy '*' -fsS --max-time 2 "$url") && [ "$served" = "$sha" ]; then
      break
    fi
    [ "$attempt" -lt 20 ] || fail "$url did not serve $sha"
    sleep 1
  done
done
echo "Both origins serve $sha"
REMOTE
}

deploy() {
  [[ $# == 1 && ${1:-} =~ ^[0-9a-f]{4,40}$ ]] || { echo "Usage: deploy.sh <sha>" >&2; exit 1; }
  export GIT_NO_REPLACE_OBJECTS=1
  root=$(git rev-parse --show-toplevel)
  cd "$root"
  changes=$(git status --porcelain --untracked-files=normal)
  [ -z "$changes" ] || { echo "deploy: dirty tree" >&2; exit 1; }
  sha=$(git rev-parse --verify "$1^{commit}")
  if [[ "$sha" != "$1"* ]] || ! git merge-base --is-ancestor "$sha" refs/remotes/origin/main; then
    echo "deploy: $1 must be an ancestor of origin/main" >&2
    exit 1
  fi
  [[ ${VM_HOST:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] || { echo "Set VM_HOST to a hostname" >&2; exit 1; }
  work=$(mktemp -d)
  trap 'rm -rf "${work:?}"' EXIT
  archive="$work/su-src-$sha.tar"
  git archive --format=tar --prefix="su-src-$sha/" "$sha" > "$archive"
  digest=$(shasum -a 256 < "$archive")
  gcloud compute scp "${iap[@]}" "$archive" "$instance:/tmp/"
  worker deploy "$sha" "$VM_HOST" "${digest%% *}"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  deploy "$@"
fi
