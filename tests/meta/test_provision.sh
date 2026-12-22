#!/usr/bin/env bash
# Run only the Node and Caddy blocks. All files stay under the test directory.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
sed -n '/^NODE_VERSION=/p; /^# Node 24,/,/^# Pinned OpenClaw\./p' \
  "$root/deploy/provision.sh" > "$tmp/node.sh"
sed -n '/^# Caddy: TLS/,/^trap - EXIT$/p' "$root/deploy/provision.sh" > "$tmp/caddy.in"
sed 's|/etc/caddy|./caddy|g' "$tmp/caddy.in" > "$tmp/caddy.sh"

cat > "$tmp/stubs.sh" <<'STUBS'
export PREFIX="$PWD/prefix" VM_HOST=worker.invalid TMPDIR="$PWD/downloads"
live=./caddy/Caddyfile
inject() {
  if [ "$scenario" = "$1" ]; then
    echo "$1" > "$TMPDIR/../fault"
    return 1
  fi
}
curl() {
  inject download
  case "$3" in
    */SHASUMS256.txt) echo "fixture  $tarball" > "$3" ;;
    *) touch "$3" ;;
  esac
}
sha256sum() { cat > /dev/null; inject checksum; }
install() { mkdir -p "${!#}"; }
rm() {
  if [ "$1" = -rf ] && [ "$2" = --one-file-system ]; then
    command rm -rf "$3"
  else
    command rm "$@"
  fi
}
tar() {
  inject extraction
  mkdir -p "$work/node/bin"
  cat > "$work/node/bin/node" <<'NODE'
#!/usr/bin/env bash
[ "$1" = --version ] || exit 1
if [ "$scenario" = version ] && [ "$0" = "$PREFIX/node/bin/node" ]; then
  echo version > fault
  echo v24.24.00
else
  echo v24.24.0
fi
NODE
  chmod +x "$work/node/bin/node"
}
mv() {
  if [ "$1" = "$work/node" ]; then
    inject move
    if [ "$scenario" = interrupted ]; then
      echo interrupted > fault
      exit 1
    fi
    [[ "$work" = "$PREFIX"/* ]] && touch staged
  fi
  command mv "$@"
}
caddy() {
  [ "$1" = validate ] && [ "$2" = --config ] || exit 2
  grep -Fq 'worker.invalid:443' "$3"
  if [ "$3" != "$live" ] && grep -Fxq original "$live"; then
    touch validated_offline
  fi
  inject validation
}
systemctl() {
  grep -Fq 'worker.invalid:443' "$live"
  inject "$1"
}
STUBS

passed=0
failed=0
trial() (
  export scenario="$2"
  mkdir "$tmp/$scenario"
  cd "$tmp/$scenario" || exit 1
  mkdir -p prefix/node downloads caddy
  touch prefix/node/original
  echo original > caddy/Caddyfile
  local result=0
  bash -euo pipefail -c 'source ../stubs.sh; source "$1"' bash "../$1.sh" || result=$?
  if [[ "$scenario" = *_ok ]]; then
    [ "$result" -eq 0 ] || exit 1
  else
    [ "$result" -ne 0 ] && grep -Fxq "$scenario" fault || exit 1
  fi
  case "$scenario" in
    node_ok) [ -x prefix/node/bin/node ] && [ -f staged ] || exit 1 ;;
    caddy_ok) [ -f validated_offline ] && grep -Fq 'worker.invalid:443' caddy/Caddyfile || exit 1 ;;
    *) [ -f prefix/node/original ] && grep -Fxq original caddy/Caddyfile || exit 1 ;;
  esac
  leftovers="$(find downloads prefix caddy -mindepth 1 ! -path 'prefix/node' \
    ! -path 'prefix/node/*' ! -path 'caddy/Caddyfile' -print)" || exit 1
  if [ -n "$leftovers" ]; then echo "Left temporary files in $scenario"; fi
  [ -z "$leftovers" ]
)
run() {
  if trial "$@"; then
    echo "PASS $2"
    passed=$((passed + 1))
  else
    echo "FAIL $2"
    failed=$((failed + 1))
  fi
}
for scenario in download checksum extraction move interrupted version node_ok; do run node "$scenario"; done
for scenario in validation enable reload caddy_ok; do run caddy "$scenario"; done
echo "provision: $passed passed, $failed failed"
[ "$failed" -eq 0 ]
