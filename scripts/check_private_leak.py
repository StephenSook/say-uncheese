"""Block private strings from the public repo.

Reads a deny list that lives OUTSIDE this repo (path in SAY_UNCHEESE_DENY, default
~/.config/say-uncheese/deny-strings.txt) and fails if any tracked or
untracked-but-not-ignored file contains one (case-insensitive). The list itself is
never printed or committed: a hit reports the file, line and list line number only.
It is a local gate (pre-commit hook); CI cannot see the private list.

Usage: python3 -I scripts/check_private_leak.py [--staged]
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = Path.home() / ".config/say-uncheese/deny-strings.txt"


def deny_list():
    path = Path(os.environ.get("SAY_UNCHEESE_DENY", DEFAULT))
    if not path.is_file():
        raise SystemExit(f"check_private_leak: deny list not found at {path}; refusing to pass")
    entries = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if line.startswith("\\#"):
            line = line[1:]  # "\#a1b2c3" is the literal "#a1b2c3"; a bare "#" line is a comment
        elif line.startswith("#"):
            continue
        if line:
            entries.append((n, line.lower()))
    if len(entries) < 5:
        raise SystemExit(f"check_private_leak: only {len(entries)} deny strings loaded (want 5+)")
    return entries


def files(staged):
    args = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    if staged:
        args = ["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"]
    out = subprocess.run(args, cwd=ROOT, capture_output=True, check=True).stdout.decode()
    return [ROOT / p for p in out.split("\0") if p]


def main(argv):
    staged = "--staged" in argv
    entries = deny_list()
    walked = files(staged)
    if not staged and len(walked) < 3:
        print(f"check_private_leak: walked only {len(walked)} files (want 3+)", file=sys.stderr)
        return 1
    hits = 0
    for f in walked:
        if not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8").lower()
        except UnicodeDecodeError:
            text = f.read_bytes().decode("latin-1").lower()
        for i, line in enumerate(text.splitlines(), 1):
            for n, needle in entries:
                if needle in line:
                    rel = f.relative_to(ROOT)
                    print(f"{rel}:{i}: matches deny-list line {n}", file=sys.stderr)
                    hits += 1
    if hits:
        print(f"check_private_leak: {hits} private string(s) found; remove them", file=sys.stderr)
        return 1
    print(f"check_private_leak: OK, {len(walked)} files walked, {len(entries)} deny strings")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
