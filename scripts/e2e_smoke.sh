#!/usr/bin/env bash
# Boot a real OpenShell gateway (Docker driver, mTLS), create one sandbox under
# policy/smoke.yaml, make one allowed and two blocked requests from inside it, and
# assert on OpenShell's own OCSF log lines. Fails on any missing line.
# Env: OPENSHELL_PREFIX (default ~/.local/opt/openshell), SMOKE_PORT (default 17690),
#      SMOKE_OUT (evidence folder, default .run/smoke).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
prefix="${OPENSHELL_PREFIX:-$HOME/.local/opt/openshell}"
port="${SMOKE_PORT:-17690}"
OS="$prefix/bin/openshell"
GW="$prefix/bin/openshell-gateway"
out="${SMOKE_OUT:-$root/.run/smoke}"
mkdir -p "$out"
find "$out" -mindepth 1 -maxdepth 1 -type f -delete
# Short path: the Docker driver binds a Unix socket under HOME (SUN_LEN is ~104 bytes on macOS).
state="$(mktemp -d /tmp/su.XXXXXX)"
export HOME="$state/home"
mkdir -p "$HOME"
export OPENSHELL_TELEMETRY_ENABLED=false
export OPENSHELL_LOCAL_TLS_DIR="$HOME/.local/state/openshell/tls"
name="su-smoke-$$"
gw_pid=""

cleanup() {
  "$OS" -g su-smoke sandbox delete "$name" >/dev/null 2>&1 || true
  if [ -n "$gw_pid" ]; then
    kill "$gw_pid" 2>/dev/null || true
    wait "$gw_pid" 2>/dev/null || true
  fi
  case "$state" in
    /tmp/su.*) chmod -R u+w "$state" 2>/dev/null || true; find "$state" -delete 2>/dev/null || true ;;
  esac
}
trap cleanup EXIT

echo "== versions"
"$OS" --version | tee "$out/version.txt"
"$GW" generate-certs --output-dir "$OPENSHELL_LOCAL_TLS_DIR" \
  --server-san host.openshell.internal > "$out/certs.txt" 2>&1
# On Linux a bridge-networked supervisor cannot reach a gateway bound to loopback
# (OpenShell: ControlSupervisorStartFailed), so use host networking there. Docker
# Desktop on macOS reaches the host through its bridge.
if [ "$(uname -s)" = "Linux" ]; then net_mode="host"; else net_mode="bridge"; fi
echo "supervisor_network_mode=$net_mode" > "$out/network-mode.txt"
cat > "$state/gateway.toml" <<TOML
[openshell]
version = 2

[openshell.gateway]
compute_driver = "docker"

[openshell.drivers.docker]
socket_path = "/var/run/docker.sock"
supervisor_network_mode = "$net_mode"
TOML

"$GW" --config "$state/gateway.toml" --port "$port" > "$out/gateway.log" 2>&1 &
gw_pid=$!
"$OS" gateway add "https://127.0.0.1:$port" --local --name su-smoke > "$out/gateway-add.txt" 2>&1

ready=0
tries=0
for tries in $(seq 1 60); do
  if "$OS" -g su-smoke status > "$out/status.txt" 2>&1; then
    ready=1
    break
  fi
  if ! kill -0 "$gw_pid" 2>/dev/null; then
    echo "gateway exited early"
    tail -20 "$out/gateway.log"
    exit 1
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then
  echo "gateway not ready after 120 s"
  tail -20 "$out/gateway.log"
  exit 1
fi
echo "== gateway ready after $tries tries"

docker build -q -t say-uncheese-sandbox:smoke "$root/sandbox" > "$out/image-id.txt"
"$OS" -g su-smoke sandbox create --name "$name" --from say-uncheese-sandbox:smoke \
  --policy "$root/policy/smoke.yaml" --no-auto-providers --detach > "$out/create.txt" 2>&1
for tries in $(seq 1 60); do
  "$OS" -g su-smoke sandbox get "$name" > "$out/sandbox-get.txt" 2>&1 || true
  if grep -q -E "Phase: Ready$" "$out/sandbox-get.txt"; then break; fi
  sleep 2
done
grep -q -E "Phase: Ready$" "$out/sandbox-get.txt" || { echo "sandbox not ready after 120 s"; cat "$out/sandbox-get.txt"; exit 1; }
echo "== sandbox ready after $tries tries"
"$OS" -g su-smoke sandbox upload "$name" "$root/tests/e2e/fetch_probe.py" \
  /sandbox/fetch_probe.py > "$out/upload.txt" 2>&1

allowed="https://httpbingo.org/anything/smoke-allowed"
wrong_path="https://httpbingo.org/anything/smoke-denied"
wrong_host="https://example.com/"
"$OS" -g su-smoke sandbox exec "$name" -- python3 /sandbox/fetch_probe.py \
  "$allowed" "$wrong_path" "$wrong_host" > "$out/probe.txt" 2>&1 || true
sleep 3
"$OS" -g su-smoke logs -n 2000 "$name" > "$out/sandbox-logs.txt" 2>&1 || true
echo "== probe output"
cat "$out/probe.txt"

fail=0
need() { # need <file> <description> <extended regex>
  if grep -E -q -- "$3" "$1"; then
    echo "PASS: $2"
  else
    echo "FAIL: $2"
    fail=1
  fi
}
need "$out/probe.txt" "allowed path answered by the origin" "smoke-allowed STATUS 200"
need "$out/probe.txt" "wrong path refused" "smoke-denied (STATUS 403|ERROR)"
need "$out/probe.txt" "wrong host refused" "example.com/ ERROR"
need "$out/sandbox-logs.txt" "OCSF allow line for the allowed path" \
  "HTTP:GET .*ALLOWED GET https://httpbingo.org/anything/smoke-allowed"
need "$out/sandbox-logs.txt" "OCSF deny line for the wrong path" "HTTP:GET .*DENIED.*smoke-denied"
need "$out/sandbox-logs.txt" "OCSF deny line for the wrong host" "NET:OPEN .*DENIED.*example.com"
if [ "$fail" -ne 0 ]; then
  echo "smoke: FAILED (evidence in $out)"
  exit 1
fi
echo "smoke: PASSED (evidence in $out)"
