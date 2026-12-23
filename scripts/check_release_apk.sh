#!/usr/bin/env bash
# A GitHub Release counts only if it carries exactly one .apk asset whose SHA-256 matches
# the record in evidence/release/android.json for that tag, and the file is a zip (an APK).
#
# usage: bash scripts/check_release_apk.sh <tag>
set -euo pipefail

tag=${1:?usage: check_release_apk.sh <tag>}
root=$(cd "$(dirname "$0")/.." && pwd)
record="$root/evidence/release/android.json"
repo=${SAY_UNCHEESE_REPO:-StephenSook/say-uncheese}

[ -f "$record" ] || { echo "FAIL: $record is missing"; exit 1; }
want=$(python3 -I -c '
import json, sys
r = json.load(open(sys.argv[1]))
if r.get("tag") != sys.argv[2]:
    sys.exit("record is for tag %r, not %r" % (r.get("tag"), sys.argv[2]))
print(r["file"], r["sha256"])
' "$record" "$tag") || { echo "FAIL: $want"; exit 1; }
file=${want% *}
sum=${want#* }

names=$(gh release view "$tag" --repo "$repo" --json assets --jq '.assets[].name')
apks=$(printf '%s\n' "$names" | grep -E '\.apk$' || true)
[ -n "$apks" ] || { echo "FAIL: release $tag has no .apk asset"; exit 1; }
[ "$(printf '%s\n' "$apks" | wc -l | tr -d ' ')" = 1 ] || { echo "FAIL: release $tag has more than one .apk asset"; exit 1; }
[ "$apks" = "$file" ] || { echo "FAIL: release asset $apks is not the recorded $file"; exit 1; }

dir=$(mktemp -d)
cleanup() { python3 -I -c 'import shutil, sys; shutil.rmtree(sys.argv[1], ignore_errors=True)' "$dir"; }
trap cleanup EXIT
gh release download "$tag" --repo "$repo" --pattern "$file" --dir "$dir"
[ -s "$dir/$file" ] || { echo "FAIL: download of $file is empty"; exit 1; }
[ "$(head -c 4 "$dir/$file" | od -An -tx1 | tr -d ' \n')" = 504b0304 ] || { echo "FAIL: $file is not a zip file"; exit 1; }
got=$(shasum -a 256 "$dir/$file" | cut -d' ' -f1)
[ "$got" = "$sum" ] || { echo "FAIL: $file hash $got does not match the record $sum"; exit 1; }
echo "OK: release $tag carries $file with the recorded SHA-256"
