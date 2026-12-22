#!/usr/bin/env bash
# Provision the Say Uncheese worker (Ubuntu 24.04, x86_64). Safe to re-run.
# Installs: Docker with buildx (Ubuntu packages; images use BuildKit-only flags), Caddy (official apt repo) for TLS on 443,
# pinned OpenShell (scripts/install_openshell.sh), Node 24 (official tarball,
# SHA-256 checked) and pinned OpenClaw plus its OpenShell plugin.
# Run on the worker from a checkout of this repo: sudo -E bash deploy/provision.sh
# Set VM_HOST to the public TLS hostname. SU_RELEASE_DIR selects a prepared release.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
: "${VM_HOST:?set VM_HOST to the public TLS hostname}"
[ "$(id -u)" -eq 0 ] || { echo "provision: run with sudo" >&2; exit 1; }
[ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ] || { echo "provision: Linux x86_64 only" >&2; exit 1; }

NODE_VERSION="24.24.0"
OPENCLAW_VERSION="2026.12.14"
SVC_USER="uncheese"
PREFIX="/opt/say-uncheese"

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
  ca-certificates curl gnupg acl openssl docker.io docker-buildx python3.12 python3.12-venv git jq \
  debian-keyring debian-archive-keyring apt-transport-https

# Caddy from its official repository.
if ! command -v caddy >/dev/null 2>&1; then
  curl -fsSL "https://dl.cloudsmith.io/public/caddy/stable/gpg.key" \
    | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -fsSL "https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt" \
    > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

# Two service users, neither can log in.
# - $API_USER runs the internet-facing API. It is NOT in the docker group.
# - $GW_USER runs the OpenShell gateway and the card worker. The gateway needs
#   the Docker socket, which is root-equivalent, so only this process gets it;
#   the API calls the worker through a private Unix socket.
# Binaries live under a root-owned prefix; the worker shares uploads with the picture origin.
API_USER="${SVC_USER}-api"
GW_USER="${SVC_USER}-gw"
# This script supports fresh machines only. An earlier single-user layout is not
# migrated: a machine that ever ran it is deleted and recreated instead.
if id -u "$SVC_USER" >/dev/null 2>&1; then
  echo "provision: legacy user $SVC_USER exists; recreate this machine instead of upgrading it" >&2
  exit 1
fi
for u in "$API_USER" "$GW_USER"; do
  id -u "$u" >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin "$u"
done
getent group uncheese-rpc >/dev/null || groupadd --system uncheese-rpc
gpasswd -M "$API_USER" uncheese-rpc
usermod -aG docker "$GW_USER"
if id -nG "$API_USER" | tr ' ' '\n' | grep -qx docker; then
  gpasswd -d "$API_USER" docker
fi
install -d -o root -g root -m 0755 "$PREFIX" "$PREFIX/state"
chown root:root "$PREFIX" "$PREFIX/state"
chmod 0755 "$PREFIX" "$PREFIX/state"
install -d -o "$API_USER" -g "$API_USER" -m 0750 "$PREFIX/state/api"
install -d -o "$GW_USER" -g "$GW_USER" -m 0750 "$PREFIX/state/gw"

# Pinned OpenShell (every tarball checked against scripts/openshell.lock).
PREFIX="$PREFIX/openshell" bash "$root/scripts/install_openshell.sh"

# Node 24, verified against the release's SHASUMS256.txt. Stage on the same filesystem.
cleanup_node() {
  if [ "$swapping" = yes ]; then
    # Preserve the backup if a recovery move itself fails.
    if [ ! -e "$work/node" ]; then
      mv "$PREFIX/node" "$work/node" || return 1
    fi
    if [ -e "$work/previous" ]; then
      mv "$work/previous" "$PREFIX/node" || return 1
    fi
  fi
  rm -rf --one-file-system "${work:?}"
}
check_node() {
  local actual
  actual="$("$1/bin/node" --version)"
  [ "$actual" = "v$NODE_VERSION" ] || { echo "provision: unexpected Node $actual" >&2; exit 1; }
}
swapping=no
work="$(mktemp -d "$PREFIX/.node.XXXXXXXX")"
trap cleanup_node EXIT
tarball="node-v$NODE_VERSION-linux-x64.tar.xz"
curl -fsSL -o "$work/$tarball" "https://nodejs.org/dist/v$NODE_VERSION/$tarball"
curl -fsSL -o "$work/SHASUMS256.txt" "https://nodejs.org/dist/v$NODE_VERSION/SHASUMS256.txt"
(cd "$work" && grep " $tarball\$" SHASUMS256.txt | sha256sum -c -)
install -d -o root -g root -m 0755 "$work/node"
tar --no-same-owner -xJf "$work/$tarball" -C "$work/node" --strip-components 1
check_node "$work/node"
swapping=yes
if [ -e "$PREFIX/node" ]; then
  mv "$PREFIX/node" "$work/previous"
fi
mv "$work/node" "$PREFIX/node"
check_node "$PREFIX/node"
swapping=no
cleanup_node
trap - EXIT

# Pinned OpenClaw.
PATH="$PREFIX/node/bin:$PATH" npm install -g --prefix "$PREFIX/openclaw" "openclaw@$OPENCLAW_VERSION"
PATH="$PREFIX/node/bin:$PATH" "$PREFIX/openclaw/bin/openclaw" --version

# Worker venv. Keep the interpreter inside the prefix, including on Ubuntu.
(
  umask 022
  venv="$PREFIX/venv"
  lock="$root/requirements-worker.txt"
  digest=$(sha256sum < "$lock")
  digest=${digest%% *}
  expected=$(awk '/^[a-zA-Z0-9].*==/ {print $1}' "$lock" | tr '[:upper:]_' '[:lower:]-' | LC_ALL=C sort)
  [[ "$digest" =~ ^[0-9a-f]{64}$ && -n "$expected" && ! -L "$venv" ]] || exit 1

  matches_lock() {
    local installed
    installed=$("$venv/bin/python" -I -B -m pip list --disable-pip-version-check \
      --format=freeze --exclude pip | tr '[:upper:]_' '[:lower:]-' | LC_ALL=C sort) || return 1
    [ "$installed" = "$expected" ]
  }

  if [[ ! -f "$venv/.lock.sha256" || $(<"$venv/.lock.sha256") != "$digest" ]] ||
      ! matches_lock; then
    # Venv scripts embed absolute paths. Build in place and restore on failure.
    work=$(mktemp -d "$PREFIX/.venv.XXXXXXXX")
    if [ -e "$venv" ]; then mv "$venv" "$work/previous"; fi
    restore_venv() {
      if [ -e "$venv" ]; then mv "$venv" "$work/failed" || return 1; fi
      if [ -e "$work/previous" ]; then mv "$work/previous" "$venv" || return 1; fi
      rm -rf "${work:?}"
    }
    trap restore_venv EXIT
    python3.12 -m venv --copies "$venv"
    "$venv/bin/python" -I -B -m pip install --require-hashes --only-binary :all: --no-deps -r "$lock"
    matches_lock
    printf '%s\n' "$digest" > "$venv/.lock.sha256"
    trap - EXIT
    rm -rf "${work:?}"
  fi
  chown -R --no-dereference root:root "$venv"
  chmod -R go-w "$venv"
)

# Every binary file is root-owned and writable by root only.
for d in node openclaw openshell; do
  chown -R --no-dereference root:root "$PREFIX/$d"
  chmod -R go-w "$PREFIX/$d"
done

# Asset origins share read-only code. Each owns only its state directory.
app="$PREFIX/app"
install -d -o root -g root -m 0755 /etc/say-uncheese
if [ -n "${SU_RELEASE_DIR:-}" ]; then
  [ -f "$SU_RELEASE_DIR/RELEASE" ] || { echo "provision: missing RELEASE" >&2; exit 1; }
  if [ ! -L "$app" ] || [ "$(readlink "$app")" != "$SU_RELEASE_DIR" ]; then
    ln -sfn "$SU_RELEASE_DIR" "$PREFIX/.app.new"
    mv -T "$PREFIX/.app.new" "$app"
  fi
else
  [ ! -L "$app" ] || { echo "provision: refusing to copy into a release" >&2; exit 1; }
  install -d -o root -g root -m 0755 "$app" "$app/services"
  install -o root -g root -m 0644 "$root/services/__init__.py" "$app/services/"
fi
for kind in picture background; do
  user="$SVC_USER-$kind"
  id -u "$user" >/dev/null 2>&1 || useradd --system --user-group --no-create-home \
    --home-dir /nonexistent --shell /usr/sbin/nologin "$user"
  # Keep the service from replacing the child while root sets its owner.
  state="$PREFIX/state/$kind"
  install -d -o root -g root -m 0700 "$state"
  if [ -L "$state/$kind" ]; then
    echo "provision: refusing a symlink at $state/$kind" >&2
    exit 1
  fi
  install -d -o "$user" -g "$user" -m 0700 "$state/$kind"
  install -d -o "$user" -g "$user" -m 0700 "$state"
  if [ -z "${SU_RELEASE_DIR:-}" ]; then
    install -d -o root -g root -m 0755 "$app/services/$kind"
    install -o root -g root -m 0644 "$root/services/$kind/"*.py "$app/services/$kind/"
  fi

  env_file="/etc/say-uncheese/$kind.env"
  if [ ! -e "$env_file" ]; then
    # Publish a complete file without replacing one created by another run.
    (
      tmp="$(mktemp "$env_file.XXXXXXXX")"
      trap 'rm -f "$tmp"' EXIT
      {
        printf '%s_ADMIN_TOKEN=' "$(printf '%s' "$kind" | tr '[:lower:]' '[:upper:]')"
        python3 -B -c 'import secrets;print(secrets.token_urlsafe(48))'
      } > "$tmp"
      ln "$tmp" "$env_file"
    )
  fi
  chown root:root "$env_file"
  chmod 0600 "$env_file"
  install -o root -g root -m 0644 "$root/deploy/systemd/say-uncheese-$kind.service" /etc/systemd/system/
done
systemctl daemon-reload
for kind in picture background; do
  systemctl enable "say-uncheese-$kind.service"
  systemctl restart "say-uncheese-$kind.service"
done

for port in 8090 8092; do
  url="http://127.0.0.1:$port/health"
  for i in $(seq 1 20); do
    if python3 -I -B -c '
import sys
from urllib.request import ProxyHandler, build_opener

try:
    with build_opener(ProxyHandler({})).open(sys.argv[1], timeout=1) as response:
        sys.exit(0 if response.status == 200 and response.read(3) == b"ok" else 1)
except OSError:
    sys.exit(1)
' "$url"; then
      break
    fi
    if [ "$i" -eq 20 ]; then
      echo "provision: $url failed after $i tries" >&2
      exit 1
    fi
    sleep 1
  done
done

# Workshop services
config=/etc/say-uncheese
credentials=$config/credentials
install -d -o root -g root -m 0700 "$credentials"
# Telegram owner channel: the gateway user reads its bot token and owner id here.
install -d -o "$GW_USER" -g "$GW_USER" -m 0700 "$config/telegram"
session=$credentials/session-key
if [ ! -e "$session" ]; then
  (
    umask 077
    tmp=$(mktemp "$credentials/.session.XXXXXXXX")
    trap 'rm -f "$tmp"' EXIT
    openssl rand -out "$tmp" 48
    ln "$tmp" "$session"
  )
fi
[[ -f "$session" && ! -L "$session" && $(wc -c < "$session") -eq 48 ]] || exit 1
chown root:root "$session"
chmod 0600 "$session"

# Keep the origin's parent private while setting permissions on the upload directory.
pictures=$PREFIX/state/picture
install -d -o root -g root -m 0700 "$pictures"
[[ -d "$pictures/picture" && ! -L "$pictures/picture" ]] || exit 1
chmod 2700 "$pictures/picture"
# The worker publishes files with group read. It also needs to touch withdrawal
# markers made by the picture service when cleaning up a retired workshop.
setfacl -m u:uncheese-gw:rwx,d:u:uncheese-gw:rw-,d:g::r-- "$pictures/picture"
setfacl -m u:uncheese-gw:--x "$pictures"
chown uncheese-picture:uncheese-picture "$pictures"

if [ -z "${SU_RELEASE_DIR:-}" ]; then
  # Standalone provisioning also needs the live runtime and its templates.
  (cd "$root" && tar --exclude=__pycache__ -cf - services policy openclaw sandbox web/public/card-core.wasm) |
    tar --no-same-owner -xf - -C "$app"
  chmod -R a=rX "$app"
fi

api_uid=$(id -u "$API_USER")
[[ "$api_uid" =~ ^[0-9]+$ && "$VM_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]] || exit 1
# Pinned OpenShell plugin. OpenClaw 2026.12.14 does not bundle it. The npm tarball bundles
# every dependency, so its sha512 covers every byte we run and no npm install happens.
# Refuse a tarball whose integrity, name or version differs from the pin, extract it into
# a new versioned folder outside the tree helper profiles copy, link its openclaw peer to
# the pinned host, then point extensions/openshell at it with one rename. Older folders
# stay, because running workshops may still link to them. A re-run skips the download only
# when the linked folder still matches its recorded tree digest.
OPENSHELL_PLUGIN="@openclaw/openshell-sandbox"
OPENSHELL_PLUGIN_VERSION="2026.12.14"
OPENSHELL_PLUGIN_INTEGRITY="sha512-jbHvSg335fkzJg8BNENC5Bd3p3OUd5Fybs25H/iroVb23u0M2W3ah2c7e0EqrAFjH9vB6flG31PGj5YtOwrraw=="
OPENSHELL_PLUGIN_URL="https://registry.npmjs.org/@openclaw/openshell-sandbox/-/openshell-sandbox-$OPENSHELL_PLUGIN_VERSION.tgz"
install -d -o root -g root -m 0755 "$PREFIX/extensions" "$PREFIX/plugins"
plugin=$PREFIX/extensions/openshell
host=$PREFIX/openclaw/lib/node_modules/openclaw
tree_tool=$root/deploy/plugin_tree.py
pin="$OPENSHELL_PLUGIN@$OPENSHELL_PLUGIN_VERSION $OPENSHELL_PLUGIN_INTEGRITY $host"
plugin_ok() {
  [ -f "$1/package.json" ] && [ "$(cat "$1/.pin" 2>/dev/null || true)" = "$pin" ] &&
    [ "$(cat "$1/.tree" 2>/dev/null || true)" = "$(python3 -I "$tree_tool" tree "$1" 2>/dev/null || true)" ]
}
if ! plugin_ok "$plugin"; then
  (
    umask 022
    stage=$(mktemp -d "$PREFIX/plugins/.stage.XXXXXX")
    dest=
    linked=no
    cleanup() {
      rm -rf -- "$stage"
      if [ "$linked" = no ] && [ -n "$dest" ]; then rm -rf -- "$dest"; fi
    }
    trap cleanup EXIT
    refuse() { echo "provision: OpenShell plugin $1" >&2; exit 1; }
    curl -fsSL --proto '=https' -o "$stage/plugin.tgz" "$OPENSHELL_PLUGIN_URL"
    [ "$(python3 -I "$tree_tool" sri "$stage/plugin.tgz")" = "$OPENSHELL_PLUGIN_INTEGRITY" ] ||
      refuse "tarball integrity does not match the pin"
    mkdir "$stage/new"
    tar -xzf "$stage/plugin.tgz" -C "$stage/new" --strip-components=1 --no-same-owner
    [ "$(jq -r '.name + "@" + .version' "$stage/new/package.json")" = \
      "$OPENSHELL_PLUGIN@$OPENSHELL_PLUGIN_VERSION" ] ||
      refuse "package is not $OPENSHELL_PLUGIN@$OPENSHELL_PLUGIN_VERSION"
    mkdir -p "$stage/new/node_modules"
    ln -s "$host" "$stage/new/node_modules/openclaw"
    printf '%s\n' "$pin" > "$stage/new/.pin"
    python3 -I "$tree_tool" tree "$stage/new" > "$stage/new/.tree"
    dest=$PREFIX/plugins/openshell-$OPENSHELL_PLUGIN_VERSION-${stage##*.}
    mv "$stage/new" "$dest"
    plugin_ok "$dest" || refuse "the new copy did not validate"
    python3 -I "$tree_tool" swap "$dest" "$plugin" || refuse "could not point $plugin at the new copy"
    linked=yes
  )
fi
plugin_ok "$plugin" || { echo "provision: the OpenShell plugin at $plugin did not validate" >&2; exit 1; }
systemctl start docker
sudo -u "$GW_USER" docker build -t say-uncheese-sandbox:live \
  --build-arg "PICTURE_HOST=pictures.$VM_HOST" \
  --build-arg "INTAKE_BASE=http://host.openshell.internal:8091" "$app/sandbox"

(
  umask 077
  cat > "$config/worker.env" <<SETTINGS
SAY_UNCHEESE_API_UID=$api_uid
SAY_UNCHEESE_MODEL_ROUTE=requesty
SAY_UNCHEESE_OWNER_ROUTES=requesty
SAY_UNCHEESE_READY_ROOM=1
SAY_UNCHEESE_READY_ROOM_SECONDS=21600
SAY_UNCHEESE_ORIGIN_ROOT=$PREFIX/state/picture
SAY_UNCHEESE_EVIDENCE_ROOT=$PREFIX/state/gw/evidence
SAY_UNCHEESE_PICTURE_HOST=pictures.$VM_HOST
SAY_UNCHEESE_BACKGROUND_HOST=backgrounds.$VM_HOST
SAY_UNCHEESE_PICTURE_ADMIN="http://127.0.0.1:8090"
SAY_UNCHEESE_GATEWAY_CLI=$PREFIX/openshell/bin/openshell
OPENSHELL_PREFIX=$PREFIX/openshell
OPENCLAW_BIN=$PREFIX/openclaw/bin/openclaw
SAY_UNCHEESE_OPENCLAW_EXTENSIONS=$PREFIX/extensions
PATH=$PREFIX/node/bin:$PREFIX/openshell/bin:/usr/local/bin:/usr/bin:/bin
SETTINGS
  echo "SAY_UNCHEESE_PAGE_ORIGIN=https://say-uncheese-web.vercel.app,https://say-uncheese.netlify.app" > "$config/api.env"
)
chown root:"$GW_USER" "$config/worker.env"
chown root:"$API_USER" "$config/api.env"
chmod 0640 "$config/worker.env" "$config/api.env"
for kind in worker api; do
  install -o root -g root -m 0644 "$root/deploy/systemd/say-uncheese-$kind.service" /etc/systemd/system/
done

# Caddy: TLS on 443 for the API host. TLS-ALPN challenge only (port 80 stays closed).
caddyfile=/etc/caddy/Caddyfile
cleanup_caddy() {
  if [ "$swapping" = yes ] && [ ! -e "$work/Caddyfile" ]; then
    if [ -e "$work/previous" ]; then
      mv "$work/previous" "$caddyfile" || return 1
    else
      rm -f "$caddyfile"
    fi
  fi
  rm -rf "${work:?}"
}
swapping=no
work="$(mktemp -d /etc/caddy/.config.XXXXXXXX)"
trap cleanup_caddy EXIT
# The CI rollback test sources just this block outside the checkout.
python3 -B -c 'import sys; sys.stdout.write(sys.stdin.read().replace("${VM_HOST}", sys.argv[1]))' \
  "$VM_HOST" < "${root:-$GITHUB_WORKSPACE}/deploy/Caddyfile.tmpl" > "$work/Caddyfile"
chmod 0644 "$work/Caddyfile"
caddy validate --config "$work/Caddyfile" --adapter caddyfile
if [ -e "$caddyfile" ]; then
  cp -p "$caddyfile" "$work/previous"
fi
swapping=yes
mv "$work/Caddyfile" "$caddyfile"
systemctl enable --now docker caddy
systemctl reload caddy
swapping=no
cleanup_caddy
trap - EXIT

# Caddy must block owner paths before the API can load the credential.
# A missing LoadCredential source would prevent the API from starting.
(
  umask 022
  digest=$credentials/owner-token.sha256
  dropin=/etc/systemd/system/say-uncheese-api.service.d
  owner_ok=no
  if [ -L "$digest" ]; then
    echo "provision: ignoring $digest (symlink)" >&2
  elif [ -f "$digest" ]; then
    # The last two octal digits must be zero. stat prints mode 0000 as 0.
    case $(stat -c '%u:%a' "$digest") in
      0:0|0:*00) owner_ok=yes ;;
      0:*) echo "provision: ignoring $digest (mode grants group or other access)" >&2 ;;
      *) echo "provision: ignoring $digest (owner must be root)" >&2 ;;
    esac
  elif [ -e "$digest" ]; then
    echo "provision: ignoring $digest (expected a regular file)" >&2
  fi

  if [ "$owner_ok" = yes ]; then
    install -d -o root -g root -m 0755 "$dropin"
    tmp=$(mktemp "$dropin/.owner.XXXXXXXX")
    trap 'rm -f "$tmp"' EXIT
    cat > "$tmp" <<'UNIT'
[Service]
LoadCredential=owner-token.sha256:/etc/say-uncheese/credentials/owner-token.sha256
Environment=SAY_UNCHEESE_OWNER_TOKEN_FILE=%d/owner-token.sha256
UNIT
    chmod 0644 "$tmp"
    mv "$tmp" "$dropin/owner.conf"
    chown root:root "$dropin/owner.conf"
  else
    rm -f "$dropin/owner.conf"
    rmdir "$dropin" 2>/dev/null || true
  fi
)
systemctl daemon-reload
systemctl enable say-uncheese-worker.service say-uncheese-api.service
if [ -z "${SU_RELEASE_DIR:-}" ] && [ -s "$credentials/requesty-api-key" ]; then
  systemctl restart say-uncheese-worker.service
  systemctl restart say-uncheese-api.service
fi

echo "provision: done for $VM_HOST"
