#!/usr/bin/env bash
# Run only against a trusted repo. Its README supplies the shell commands.
set -euo pipefail
if (( $# < 1 || $# > 2 )) || [[ ! "$1" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "usage: clean_seat.sh <40-hex commit SHA> [source]" >&2
  exit 2
fi
sha="$(tr 'A-F' 'a-f' <<< "$1")"
default="https://github.com/StephenSook/say-uncheese"
repo="${2:-$default}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
# The README asks for Python 3.12, so its python3 steps run on 3.12 here.
if ! py="$(command -v python3.12)"; then
  echo "FAIL clean seat needs python3.12, as the README says" >&2
  exit 1
fi
mkdir "$work/bin"
ln -s "$py" "$work/bin/python3"
export PATH="$work/bin:$PATH"

for mode in shallow full; do
  folder="$work/$mode"
  mkdir "$folder"
  seat="$folder/say-uncheese"
  args=(--no-local --no-checkout)
  fetch=(fetch --no-tags)
  if [[ "$mode" == shallow ]]; then
    args+=(--depth 1)
    fetch+=(--depth 1)
  fi
  echo "[$mode] git clone ${args[*]} into say-uncheese"
  if ! git clone "${args[@]}" -- "$repo" "$seat"; then
    echo "FAIL clone" >&2
    exit 1
  fi
  if [[ "$(git -C "$seat" rev-parse HEAD)" != "$sha" ]]; then
    git -C "$seat" "${fetch[@]}" origin "$sha"
  fi
  git -C "$seat" checkout --detach "$sha"
  actual="$(git -C "$seat" rev-parse HEAD)"
  if [[ "$actual" != "$sha" ]]; then
    echo "FAIL $mode clone expected $sha, got $actual" >&2
    exit 1
  fi
  depth="$(git -C "$seat" rev-parse --is-shallow-repository)"
  if [[ "$mode:$depth" != shallow:true && "$mode:$depth" != full:false ]] ||
     [[ "$mode" == shallow && "$(git -C "$seat" rev-list --count HEAD)" != 1 ]]; then
    echo "FAIL unexpected history depth" >&2
    exit 1
  fi
  echo "PASS clone ($mode) $actual"
  (
    cd "$folder"
    python3 -I -B - "$default" <<'PY'
import re
import shlex
import subprocess
import sys
from pathlib import Path

readme = Path("say-uncheese/README.md").read_text()
sections = re.split(r"(?m)^## Check it yourself[ \t]*$", readme)
if len(sections) != 2:
    sys.exit("FAIL expected one Check it yourself section")
section = re.split(r"(?m)^## ", sections[1], maxsplit=1)[0]
blocks = re.findall(r"(?ms)^```sh[ \t]*\n(.*?)^```[ \t]*$", section)
if len(blocks) < 2:
    sys.exit("FAIL expected two sh blocks")
steps = [line for block in blocks[:2] for line in block.splitlines()
         if line.strip() and not line.lstrip().startswith("#")]
# The caller already performed the README clone, with the requested depth and source.
if not steps or shlex.split(steps[0]) != ["git", "clone", sys.argv[1]]:
    sys.exit("FAIL README clone command changed")
if not re.search(r"(?m)^python3 -I -B eval/core_scene\.py --verify \S+$", blocks[1]):
    sys.exit("FAIL missing saved run verification")

# Use one shell so cd and other changes carry over to the next command.
commands = ["set -eo pipefail"]
for step in steps[1:]:
    commands.extend(["echo " + shlex.quote("RUN " + step), step, "echo PASS"])
result = subprocess.run(["bash", "-c", "\n".join(commands)])
if result.returncode:
    sys.exit(f"FAIL README command (exit {result.returncode})")
PY
  )
done
