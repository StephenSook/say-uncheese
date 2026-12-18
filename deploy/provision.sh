#!/usr/bin/env bash
# Provision the Say Uncheese worker (Ubuntu 24.04, x86_64). Safe to re-run.
# Installs: Docker (Ubuntu package), Caddy (official apt repo) for TLS on 443,
# pinned OpenShell (scripts/install_openshell.sh), Node 24 (official tarball,
# SHA-256 checked) and pinned OpenClaw plus its OpenShell plugin.
# Run on the worker from a checkout of this repo: sudo -E bash deploy/provision.sh
# Env: VM_HOST (public TLS hostname, required).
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
  ca-certificates curl gnupg docker.io python3.12 python3.12-venv git jq \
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
#   the API reaches the gateway over mutual TLS, never through Docker.
# Binaries live under a root-owned prefix; each user may write only its state dir.
API_USER="${SVC_USER}-api"
GW_USER="${SVC_USER}-gw"
# The first version of this script used one user ($SVC_USER) that owned the whole
# prefix. Treat anything it could have touched as untrusted: stop its processes,
# delete the account, and reinstall every binary below from verified downloads.
if id -u "$SVC_USER" >/dev/null 2>&1; then
  pkill -KILL -u "$SVC_USER" 2>/dev/null || true
  crontab -r -u "$SVC_USER" 2>/dev/null || true
  loginctl disable-linger "$SVC_USER" 2>/dev/null || true
  userdel --remove "$SVC_USER" 2>/dev/null || userdel "$SVC_USER"
  for d in node openclaw openshell state; do
    [ -e "$PREFIX/$d" ] && rm -rf --one-file-system "${PREFIX:?}/$d"
  done
fi
for u in "$API_USER" "$GW_USER"; do
  id -u "$u" >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin "$u"
done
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

# Node 24, verified against the release's SHASUMS256.txt. Always reinstalled into a
# fresh directory and swapped in, so the skip decision never runs a binary from disk.
work="$(mktemp -d)"
tarball="node-v$NODE_VERSION-linux-x64.tar.xz"
curl -fsSL -o "$work/$tarball" "https://nodejs.org/dist/v$NODE_VERSION/$tarball"
curl -fsSL -o "$work/SHASUMS256.txt" "https://nodejs.org/dist/v$NODE_VERSION/SHASUMS256.txt"
(cd "$work" && grep " $tarball\$" SHASUMS256.txt | sha256sum -c -)
install -d -o root -g root -m 0755 "$work/node"
tar --no-same-owner -xJf "$work/$tarball" -C "$work/node" --strip-components 1
[ -e "$PREFIX/node" ] && rm -rf --one-file-system "${PREFIX:?}/node"
mv "$work/node" "$PREFIX/node"
rm -rf "$work"
"$PREFIX/node/bin/node" --version

# Pinned OpenClaw.
PATH="$PREFIX/node/bin:$PATH" npm install -g --prefix "$PREFIX/openclaw" "openclaw@$OPENCLAW_VERSION"
PATH="$PREFIX/node/bin:$PATH" "$PREFIX/openclaw/bin/openclaw" --version

# Every binary file is root-owned and writable by root only.
for d in node openclaw openshell; do
  chown -R --no-dereference root:root "$PREFIX/$d"
  chmod -R go-w "$PREFIX/$d"
done

# Caddy: TLS on 443 for the API host. TLS-ALPN challenge only (port 80 stays closed).
cat > /etc/caddy/Caddyfile <<CADDY
{
	auto_https disable_redirects
}

$VM_HOST:443 {
	encode gzip
	reverse_proxy 127.0.0.1:8080
	header {
		-Server
		Strict-Transport-Security "max-age=31536000"
	}
}
CADDY
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl enable --now docker caddy
systemctl reload caddy
echo "provision: done for $VM_HOST"
