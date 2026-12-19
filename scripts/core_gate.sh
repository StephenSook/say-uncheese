#!/usr/bin/env bash
# Pick the core gate's base for this event, then run the gate.
# pull_request: only PRs into main are gated, against origin/main.
# push: the previous tip, or a merge's first parent. Local runs use origin/main.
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
  push)
    if ! git rev-parse --verify --quiet HEAD^1 >/dev/null; then
      echo "core gate: root commit or missing parent history" >&2
      exit 1
    fi
    if [ -n "${BEFORE:-}" ]; then
      if [[ ! "$BEFORE" =~ ^[[:xdigit:]]{40}$ || "$BEFORE" =~ ^0+$ ]]; then
        echo "core gate: BEFORE must be a nonzero commit SHA" >&2
        exit 1
      fi
      base="$(git rev-parse --verify "$BEFORE^{commit}")"
    elif git rev-parse --verify --quiet HEAD^2 >/dev/null; then
      base="HEAD^1"
    else
      echo "core gate: BEFORE is required for a non-merge push" >&2
      exit 1
    fi
    ;;
  "") base="origin/main" ;;
  *) echo "core gate: unknown event ${EVENT}"; exit 1 ;;
esac
python3 -B -I "$checker" --base "$base"
