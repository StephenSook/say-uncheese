#!/usr/bin/env bash
# Assert the worker's privilege layout and pinned tools after provisioning.
# Run on the worker: sudo bash deploy/check_worker.sh. Exits non-zero on the first failure.
set -uo pipefail
PREFIX="/opt/say-uncheese"
fails=0
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }

in_group() { id -nG "$1" 2>/dev/null | tr ' ' '\n' | grep -qx "$2"; }
owner() { stat -c '%U:%G %a' "$1"; }

check "prefix owned by root, mode 755" '[ "$(owner "$PREFIX")" = "root:root 755" ]'
check "state dir owned by root, mode 755" '[ "$(owner "$PREFIX/state")" = "root:root 755" ]'
check "api state owned by api user" '[ "$(owner "$PREFIX/state/api")" = "uncheese-api:uncheese-api 750" ]'
check "gateway state owned by gateway user" '[ "$(owner "$PREFIX/state/gw")" = "uncheese-gw:uncheese-gw 750" ]'
check "api user NOT in docker group" 'id -u uncheese-api >/dev/null && ! in_group uncheese-api docker'
check "gateway user in docker group" 'in_group uncheese-gw docker'
check "no legacy single-user account (fresh machines only)" '! id -u uncheese >/dev/null 2>&1'
# Every file under the prefix (state dirs excluded) is root-owned, and no file or
# directory is group- or world-writable. Symlinks are skipped for the mode test
# (a link's own mode is always 777) but must still be owned by root.
check "every installed file owned by root, none writable by others" \
  '[ -z "$(find "$PREFIX" -path "$PREFIX/state/api" -prune -o -path "$PREFIX/state/gw" -prune -o -path "$PREFIX/state/picture" -prune -o -path "$PREFIX/state/background" -prune -o \( ! -user root -o ! -group root -o \( ! -type l -perm /022 \) \) -print -quit)" ]'

# A symlink must resolve inside the installed trees (never into a state dir), to an
# existing root:root target that no one else can write.
bad_symlinks() {
  find "$PREFIX" -path "$PREFIX/state" -prune -o -type l -print | while read -r l; do
    t="$(readlink -f "$l")" || { echo "$l"; continue; }
    case "$t" in
      "$PREFIX"/node/* | "$PREFIX"/openclaw/* | "$PREFIX"/openshell/* | "$PREFIX"/plugins/* | "$PREFIX"/releases/* | "$PREFIX"/venv/*) ;;
      *) echo "$l"; continue ;;
    esac
    [ -e "$t" ] || { echo "$l"; continue; }
    [ "$(stat -c '%U:%G' "$t")" = "root:root" ] || { echo "$l"; continue; }
    [ -z "$(find "$t" -maxdepth 0 -perm /022)" ] || echo "$l"
  done
}
check "symlinks resolve to root-owned targets inside the installed trees" '[ -z "$(bad_symlinks | head -1)" ]'
check "the file walk saw the installed tree (floor 1000 files)" \
  '[ "$(find "$PREFIX/node" "$PREFIX/openclaw" "$PREFIX/openshell" -type f | wc -l)" -ge 1000 ]'

# Only root and the gateway user may run with the docker group, counting the real,
# effective, saved and filesystem group IDs as well as the supplementary groups.
docker_gid="$(getent group docker | cut -d: -f3)"
gw_uid="$(id -u uncheese-gw)"
docker_holders() {
  for s in /proc/[0-9]*/status; do
    awk -v g="$docker_gid" '
      /^Uid:/ {u = $2}
      /^Gid:/ {for (i = 2; i <= 5; i++) if ($i == g) hit = 1}
      /^Groups:/ {for (i = 2; i <= NF; i++) if ($i == g) hit = 1}
      END {if (hit) print u}' "$s" 2>/dev/null
  done | sort -u | grep -v -x -e 0 -e "$gw_uid"
}
check "only root and the gateway user hold the docker group" '[ -z "$(docker_holders)" ]'
check "node 24.24.0" '[ "$("$PREFIX/node/bin/node" --version)" = "v24.24.0" ]'
check_version() {
  local tool="$1" expected="$2" output name version
  output="$("$PREFIX/$tool/bin/$tool" --version)" || return 1
  [ "$output" = "$expected" ] && return 0
  read -r name version _ <<< "$output"
  [ "$(tr '[:upper:]' '[:lower:]' <<< "$name")" = "$tool" ] && [ "$version" = "$expected" ]
}
check "openclaw 2026.12.14" 'PATH="$PREFIX/node/bin:$PATH" check_version openclaw 2026.12.14'
check "openshell 0.1.12" 'check_version openshell 0.1.12'
check "docker active" 'systemctl is-active --quiet docker'
# Kept after the version block, which tests/meta/test_worker_versions.sh runs without a worker.
rpc_only_api() {
  local entry gid users
  entry=$(getent group uncheese-rpc) || return 1
  IFS=: read -r _ _ gid users <<< "$entry"
  [ "$users" = uncheese-api ] && in_group uncheese-api uncheese-rpc || return 1
  getent passwd | awk -F: -v gid="$gid" '$4 == gid && $1 != "uncheese-api" {exit 1}'
}
check "rpc group contains only the api" 'rpc_only_api'
socket=/run/say-uncheese/worker.sock
check "worker socket $socket" '[ -S "$socket" ] && [ "$(owner "$socket")" = "uncheese-gw:uncheese-rpc 660" ]'
check "worker runtime directory" '[ "$(owner /run/say-uncheese)" = "uncheese-gw:uncheese-rpc 750" ]'
check "worker active" 'systemctl is-active --quiet say-uncheese-worker.service'
check "api active" 'systemctl is-active --quiet say-uncheese-api.service'
credentials=/etc/say-uncheese/credentials
check "credential directory" '[ "$(owner "$credentials")" = "root:root 700" ]'
for name in session-key requesty-api-key; do
  file=$credentials/$name
  if [[ "$name" = session-key || -e "$file" || -L "$file" ]]; then
    check "$name private" '[[ -f "$file" && -s "$file" && ! -L "$file" && $(owner "$file") = "root:root 600" ]]'
  fi
done
check "worker venv imports" 'sudo -u uncheese-gw "$PREFIX/venv/bin/python" -I -B -c "import grpc, yaml, PIL, numpy, cv2"'
check "caddy active" 'systemctl is-active --quiet caddy'
check_listeners() {
  local listeners
  listeners=$(ss -Hltn) || return 1
  awk '$4 !~ /^(127\.|\[::1\]|\[::ffff:127\.)/ && $4 !~ /:(22|443)$/ && NF {exit 1}' <<< "$listeners"
}
check "only 22 and 443 listening publicly" 'check_listeners'

echo "check_worker: $fails failure(s)"
[ "$fails" -eq 0 ]
