#!/usr/bin/env bash
# Plants a file whose hash is forbidden and expects the check to go red, then green after removal.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cd "$tmp"; git init -q -b main
mkdir -p scripts
printf 'planted-bytes\n' > planted.bin
for i in 1 2 3; do echo "f$i" > "f$i.txt"; done
cp "$root/scripts/check_forbidden_files.sh" scripts/
{ echo "# test"; shasum -a 256 planted.bin | awk '{print $1}'; } > scripts/forbidden_hashes.txt
if bash scripts/check_forbidden_files.sh >/dev/null 2>&1; then echo "FAIL: planted forbidden file not caught"; exit 1; fi
rm planted.bin
bash scripts/check_forbidden_files.sh >/dev/null || { echo "FAIL: clean tree reported red"; exit 1; }
echo "PASS: forbidden-file check red on a planted file, green without it"
