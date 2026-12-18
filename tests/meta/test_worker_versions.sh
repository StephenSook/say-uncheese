#!/usr/bin/env bash
# Run the worker's version checks against shell fixtures, without a worker.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
sed -n '
  s|^PREFIX=.*|PREFIX="$PWD"|
  1,/^check() /p
  /^check "node /,/^check "docker active"/ { /^check "docker active"/!p; }
  /^echo "check_worker:/,$p
' "$root/deploy/check_worker.sh" > checks.sh

for tool in node openclaw openshell; do
  mkdir -p "$tool/bin"
  cat > "$tool/bin/$tool" <<'STUB'
#!/usr/bin/env bash
[ "$1" = --version ] || exit 1
case "$0" in
  */node) echo v24.24.0 ;;
  */openclaw) echo "$CLAW" ;;
  */openshell) echo "$SHELL_VERSION" ;;
esac
STUB
  chmod +x "$tool/bin/$tool"
done

passed=0
failed=0
expect() {
  local result=0
  CLAW="$1" SHELL_VERSION="$2" bash checks.sh > actual || result=$?
  if [ "$result" -ne "$3" ] || ! grep -Fxq "$4 openclaw 2026.12.14" actual ||
      ! grep -Fxq "$5 openshell 0.1.12" actual; then
    echo "FAIL for $1 and $2"
    cat actual
    failed=$((failed + 1))
  else
    echo "PASS for $1 and $2"
    passed=$((passed + 1))
  fi
}
expect 'OpenClaw 2026.12.14 (build)' 'openshell 0.1.12' 0 PASS PASS
expect '2026.12.14' '0.1.12' 0 PASS PASS
expect 'OpenClaw 2026.12.140' 'openshell 0.1.12' 1 FAIL PASS
expect 'OpenClaw 2026.12.14' 'openshell 0.1.120' 1 PASS FAIL
expect 'OpenClaw 2026x12x14' 'openshell 0x1x12' 1 FAIL FAIL
expect 'OpenClaw unknown 2026.12.14' 'openshell unknown 0.1.12' 1 FAIL FAIL
echo "worker versions: $passed passed, $failed failed"
[ "$failed" -eq 0 ]
