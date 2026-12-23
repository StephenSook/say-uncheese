#!/usr/bin/env bash
# SB01: after the time in FREEZE.md, a staged change to a frozen path stops the commit.
# Set SAY_UNCHEESE_FREEZE_REASON to let a claim-correcting change through; the reason is printed.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
[[ -f "$root/FREEZE.md" ]] || exit 0
python3 -I - "$root" <<'PY'
import os
import re
import subprocess
import sys
from datetime import UTC, datetime

root = sys.argv[1]
text = open(os.path.join(root, "FREEZE.md"), encoding="utf-8").read()
found = re.search(r"(?m)^freeze: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z)$", text)
if not found:
    sys.exit("freeze: no readable time in FREEZE.md (want 'freeze: YYYY-MM-DDTHH:MMZ')")
start = datetime.strptime(found[1], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
if datetime.now(UTC) < start:
    sys.exit(0)

rules = []
for line in text.splitlines():
    entry = re.fullmatch(r"- `([^`]+)`(?: except `([^`]+)`)?", line.strip())
    if entry:
        rules.append((entry[1], entry[2]))


def covers(pattern, path):
    return path.startswith(pattern) if pattern.endswith("/") else path == pattern


def frozen(path):
    return any(covers(p, path) and not (skip and covers(skip, path)) for p, skip in rules)


listed = subprocess.run(
    ["git", "-C", root, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRD"],
    check=True, capture_output=True,
).stdout.decode()
staged = [p for p in listed.split("\0") if p]
hits = [p for p in staged if frozen(p)]
if not hits:
    sys.exit(0)
reason = os.environ.get("SAY_UNCHEESE_FREEZE_REASON", "").strip()
for path in hits:
    if reason:
        print(f"freeze: {path} allowed: {reason}")
    else:
        print(f"freeze: {path} is frozen since {found[1]}", file=sys.stderr)
if not reason:
    sys.exit("freeze: only claim-correcting changes may touch these paths. "
             "Set SAY_UNCHEESE_FREEZE_REASON to say which claim, or leave the path alone.")
PY
