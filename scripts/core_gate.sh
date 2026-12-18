#!/usr/bin/env bash
# Pick the core gate's base for this event, then run the gate.
# pull_request: only PRs into main are gated, against origin/main.
# push: the commit's first parent. No event (a local run): origin/main.
set -euo pipefail
# CI can run a trusted copy of this wrapper outside the checkout.
root="$(git rev-parse --show-toplevel)"
cd "$root"
checker=scripts/check_core_gate.py
case "${EVENT:-}" in
  pull_request)
    if [ "${BASE_REF:-}" != "main" ]; then
      echo "base is ${BASE_REF:-unset}, not main: gate not applied"
      exit 0
    fi
    base="$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')"
    checker="$(mktemp)"
    trap 'unlink "$checker"' EXIT
    git show "$base:scripts/check_core_gate.py" > "$checker"
    [ -s "$checker" ] || { echo "core gate: empty base checker" >&2; exit 1; }
    ;;
  push) base="HEAD^1" ;;
  "") base="origin/main" ;;
  *) echo "core gate: unknown event ${EVENT}"; exit 1 ;;
esac
python3 -B -I "$checker" --base "$base"
