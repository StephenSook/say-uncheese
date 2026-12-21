#!/usr/bin/env bash
set -euo pipefail
if [[ -z "${OFFLIMITS:-}" ]]; then
  echo "offlimits: check did not run (no list)"
  exit 0
fi
if [[ ! -f "$OFFLIMITS" ]]; then
  echo "offlimits: no list at $OFFLIMITS. Fix the path or unset OFFLIMITS." >&2
  exit 1
fi
python3 -I - "$OFFLIMITS" <<'PY'
import re
import subprocess
import sys
from pathlib import Path


def colour(value):
    digits = value.lstrip("#")
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return tuple(bytes.fromhex(digits))


blocked = set()
for n, line in enumerate(Path(sys.argv[1]).read_text().splitlines(), 1):
    value = line.strip()
    if not value:
        continue
    if not re.fullmatch(r"#?(?:[a-fA-F0-9]{3}){1,2}", value):
        sys.exit(f"offlimits: invalid hex on list line {n}")
    blocked.add(colour(value))

hex_code = re.compile(r"#(?:[a-f0-9]{3}){1,2}(?![\w-])", re.I)
rgb = re.compile(r"\brgb\(\s*(\d+)\s*(?:,|\s)\s*(\d+)\s*(?:,|\s)\s*(\d+)\s*\)", re.I)


def matches(lines):
    text = "\n".join(lines)
    return any(colour(m[0]) in blocked for m in hex_code.finditer(text)) or any(
        tuple(map(int, m.groups())) in blocked for m in rgb.finditer(text)
    )


# Zero context keeps unchanged colours out. Only parse additions after a hunk header.
diff = subprocess.check_output([
    "git", "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv",
    "--unified=0", "--src-prefix=a/", "--dst-prefix=b/", "--diff-filter=ACMR",
]).decode("utf-8", "replace")
file = None
added = []
for line in [*diff.split("\n"), "diff --git "]:
    if line.startswith(("diff --git ", "@@ ")):
        if matches(added):
            sys.exit(f"offlimits: {file} adds a listed colour")
        added = []
        in_hunk = line.startswith("@@ ")
    elif line.startswith("+++ ") and not in_hunk:
        file = line[4:].removeprefix("b/")
    elif line.startswith("+") and in_hunk:
        added.append(line[1:])
PY
