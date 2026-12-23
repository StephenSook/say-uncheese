#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 4 || -z "$1" || -z "$2" || -z "$3" || -z "$4" ]]; then
  echo "usage: verify_commit.sh <commit> <path> <want-present-string> <want-absent-string>" >&2
  exit 2
fi

ref="$1:$2"
if ! contents=$(git show --end-of-options "$ref" -- 2>/dev/null); then
  echo "verify_commit: git show failed for $ref" >&2
  exit 1
fi
if [[ "$contents" != *"$3"* ]]; then
  echo "verify_commit: $ref is missing '$3' (want-1)" >&2
  exit 1
fi
if [[ "$contents" == *"$4"* ]]; then
  echo "verify_commit: $ref still contains '$4' (want-0)" >&2
  exit 1
fi
