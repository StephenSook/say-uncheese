#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
git init -q
mkdir -p scripts docs deploy .github/workflows web ios android
cp "$root/scripts/check_env.sh" scripts/
echo 'import os; os.getenv("VISIBLE")' > app.py
echo '| `VISIBLE` | operator | no | empty |' > docs/ENV.md
echo 'export VISIBLE=""' > scripts/env.example.sh
check() { bash scripts/check_env.sh; }
reject() {
  if check > result 2>&1; then
    echo "missed $1" >&2
    exit 1
  fi
  grep -Fq "$1" result
  echo "rejected $1"
}
check
echo 'os.environ["PY_READ"]' >> app.py
echo 'echo "$DEPLOY_READ"' > deploy/test.sh
echo 'echo "${SCRIPT_READ:-}"' > scripts/test.sh
echo 'process.env.WEB_READ; import.meta.env.VITE_READ' > web/config.ts
echo 'System.getenv("ANDROID_READ")' > android/app.kt
echo 'ProcessInfo.processInfo.environment["IOS_READ"]' > ios/App.swift
echo 'run: echo "${{ env.CI_READ }}"' > .github/workflows/check.yml
for name in PY_READ DEPLOY_READ SCRIPT_READ WEB_READ VITE_READ ANDROID_READ IOS_READ CI_READ; do
  reject "undocumented: $name"
done
rm app.py deploy/test.sh scripts/test.sh web/config.ts android/app.kt ios/App.swift .github/workflows/check.yml
echo 'import os; os.getenv("VISIBLE")' > app.py
echo '| `OBSOLETE` | operator | no | empty |' >> docs/ENV.md
reject "unused: OBSOLETE"
echo '| `VISIBLE` | operator | no | empty |' > docs/ENV.md
for value in sk-test ghp_test AKIAfake AIzafake "$(printf '%021d' 0)" "ZZZZZZZZZZZZZZZZZZZZZ"; do
  echo "export VISIBLE=$value" > scripts/env.example.sh
  reject "unsafe example: VISIBLE"
done
echo 'export VISIBLE=""' > scripts/env.example.sh
check
cd "$root"
bash scripts/check_env.sh
