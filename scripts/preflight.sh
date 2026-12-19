#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
failed=0
expected="python node rust openshell gitleaks zizmor vercel netlify-cli"
seen=""
while IFS='=' read -r name pin || [[ -n "$name" ]]; do
  case "$name" in
    vercel|netlify-cli)
      # scripts/deploy_front.sh checks the local CLIs against these pins before it deploys.
      [[ "$pin" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
      seen="${seen:+$seen }$name"
      continue ;;
    rust) command_line=(rustc --version) ;;
    gitleaks) command_line=(gitleaks version) ;;
    python|node|openshell|zizmor) command_line=("$name" --version) ;;
    *) echo "Unknown tool in versions.lock" >&2; exit 1 ;;
  esac
  seen="${seen:+$seen }$name"
  actual=unavailable
  if output="$("${command_line[@]}" 2>/dev/null)"; then
    read -r first second _ <<< "$output"
    candidate="${second:-$first}"
    if [[ "$candidate" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      actual="${candidate#v}"
    fi
  fi
  printf '%s pinned=%s installed=%s\n' "$name" "$pin" "$actual"
  if [[ "$actual" != "$pin" || "$actual" = unavailable ]]; then failed=1; fi
  if [[ "$name" = openshell ]] && ! grep -Fxq "version=$pin" scripts/openshell.lock; then
    echo "OpenShell lock mismatch" >&2
    failed=1
  fi
done < versions.lock
if [[ "$seen" != "$expected" ]]; then
  echo "Expected pins in order: $expected" >&2
  failed=1
fi
exit "$failed"
