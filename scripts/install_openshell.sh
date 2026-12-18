#!/usr/bin/env bash
# Install the pinned OpenShell release (Linux x86_64) into $PREFIX, verifying every
# tarball against scripts/openshell.lock. Layout matches what the gateway expects:
#   $PREFIX/bin/{openshell,openshell-gateway,openshell-prover}
#   $PREFIX/libexec/openshell/openshell-driver-docker
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local/opt/openshell}"
lock="$root/scripts/openshell.lock"
version="$(sed -n 's/^version=//p' "$lock")"
[ -n "$version" ] || { echo "install_openshell: no version in $lock" >&2; exit 1; }
[ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ] || { echo "install_openshell: Linux x86_64 only (use the local prefix on a Mac)" >&2; exit 1; }
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
grep -E '^[0-9a-f]{64}  ' "$lock" > "$work/SHA256SUMS"
n="$(wc -l < "$work/SHA256SUMS")"; [ "$n" -eq 4 ] || { echo "install_openshell: want 4 pinned files, found $n" >&2; exit 1; }
while read -r _sum name; do
  curl -fsSL --retry 3 -o "$work/$name" "https://github.com/NVIDIA/OpenShell/releases/download/v$version/$name"
done < "$work/SHA256SUMS"
(cd "$work" && sha256sum -c SHA256SUMS)
mkdir -p "$PREFIX/bin" "$PREFIX/libexec/openshell" "$work/x"
for t in "$work"/*.tar.gz; do tar -xzf "$t" -C "$work/x"; done
place() {
  local name="$1" dest="$2" found
  found="$(find "$work/x" -type f -name "$name" | head -1)"
  [ -n "$found" ] || { echo "install_openshell: $name not found in the tarballs" >&2; exit 1; }
  install -m 0755 "$found" "$dest/$name"
}
place openshell "$PREFIX/bin"
place openshell-gateway "$PREFIX/bin"
place openshell-prover "$PREFIX/bin"
place openshell-driver-docker "$PREFIX/libexec/openshell"
"$PREFIX/bin/openshell" --version
echo "install_openshell: $version installed into $PREFIX"
