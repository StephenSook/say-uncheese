#!/usr/bin/env bash
# Pick the core gate's base for this event, then run the gate.
# pull_request: only PRs into main are gated, against origin/main.
# push: the commit's first parent. No event (a local run): origin/main.
set -euo pipefail
cd "$(dirname "$0")/.."
case "${EVENT:-}" in
  pull_request)
    if [ "${BASE_REF:-}" != "main" ]; then
      echo "base is ${BASE_REF:-unset}, not main: gate not applied"
      exit 0
    fi
    base="origin/main"
    ;;
  push) base="HEAD^1" ;;
  "") base="origin/main" ;;
  *) echo "core gate: unknown event ${EVENT}"; exit 1 ;;
esac
python3 -I scripts/check_core_gate.py --base "$base"
