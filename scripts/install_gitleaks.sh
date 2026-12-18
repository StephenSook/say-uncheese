#!/usr/bin/env bash
# Download the pinned gitleaks release into a directory and check its SHA-256 (CI only).
set -euo pipefail
dest="${1:?usage: install_gitleaks.sh <directory>}"
v=8.30.1
sum=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
url="https://github.com/gitleaks/gitleaks/releases/download/v${v}/gitleaks_${v}_linux_x64.tar.gz"
curl -fsSL -o "$dest/gitleaks.tgz" "$url"
echo "$sum  $dest/gitleaks.tgz" > "$dest/gitleaks.sha256"
sha256sum -c "$dest/gitleaks.sha256"
tar -xzf "$dest/gitleaks.tgz" -C "$dest" gitleaks
"$dest/gitleaks" version
