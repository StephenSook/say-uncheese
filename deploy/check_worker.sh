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
check "api user NOT in docker group" '! in_group uncheese-api docker'
check "gateway user in docker group" 'in_group uncheese-gw docker'
check "legacy user not in docker group" '! id -u uncheese >/dev/null 2>&1 || ! in_group uncheese docker'
check "no binary dir writable by a service user" \
  '[ -z "$(find "$PREFIX/node" "$PREFIX/openclaw" "$PREFIX/openshell" -maxdepth 2 \( -user uncheese -o -user uncheese-api -o -user uncheese-gw \) -print -quit 2>/dev/null)" ]'
check "node 24.24.0" '[ "$("$PREFIX/node/bin/node" --version)" = "v24.24.0" ]'
check "openclaw 2026.12.14" 'PATH="$PREFIX/node/bin:$PATH" "$PREFIX/openclaw/bin/openclaw" --version | grep -q "2026.12.14"'
check "openshell 0.1.12" '"$PREFIX/openshell/bin/openshell" --version | grep -q "0.1.12"'
check "docker active" 'systemctl is-active --quiet docker'
check "caddy active" 'systemctl is-active --quiet caddy'
check "only 22 and 443 listening publicly" \
  '[ -z "$(ss -Hltn | awk "{print \$4}" | grep -v -E "^(127\.|\[::1\]|\[::ffff:127\.)" | grep -v -E ":(22|443)$")" ]'

echo "check_worker: $fails failure(s)"
[ "$fails" -eq 0 ]
