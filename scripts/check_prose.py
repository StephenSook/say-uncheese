"""Prose check for the repo's human-facing docs.

Fails on em dashes, en dashes, curly quotes and a short list of tired words in
Markdown and text files. Fenced code blocks are skipped. LICENSE is skipped (it is
the verbatim Apache-2.0 text). Prints how many files it walked and floors it.

Usage: python3 -I scripts/check_prose.py [paths...]
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BANNED_CHARS = {
    "\u2014": "em dash",
    "\u2013": "en dash",
    "\u201c": "curly quote",
    "\u201d": "curly quote",
    "\u2018": "curly quote",
    "\u2019": "curly quote",
}
BANNED_WORDS = [
    "delve into",
    "leverage",
    "robust",
    "comprehensive",
    "seamless",
    "seamlessly",
    "powerful",
    "sophisticated",
    "elevate",
    "empower",
    "intuitive",
    "cutting-edge",
    "revolutionary",
    "amazing",
    "effortlessly",
    "streamline",
    "unlocked",
    "ecosystem",
    "easily",
    "simply",
    "it's worth noting",
    "it's important to remember",
]
WORD_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in BANNED_WORDS) + r")\b", re.I)
SUFFIXES = {".md", ".txt"}
SKIP = {"LICENSE"}


def tracked_docs():
    out = (
        subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split("\0")
    )
    return [ROOT / p for p in out if p and Path(p).suffix in SUFFIXES and Path(p).name not in SKIP]


def problems_in(text):
    found = []
    in_fence = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for ch, label in BANNED_CHARS.items():
            if ch in line:
                found.append((n, label))
        for m in WORD_RE.finditer(line):
            found.append((n, f"word '{m.group(1)}'"))
    return found


def main(argv):
    files = [Path(a) for a in argv] if argv else tracked_docs()
    if not argv and len(files) < 3:
        print(f"check_prose: walked only {len(files)} files (want at least 3)", file=sys.stderr)
        return 1
    bad = 0
    for f in files:
        for n, label in problems_in(f.read_text(encoding="utf-8")):
            print(f"{f}:{n}: {label}", file=sys.stderr)
            bad += 1
    if bad:
        print(f"check_prose: {bad} problem(s); rewrite the sentence", file=sys.stderr)
        return 1
    print(f"check_prose: OK, {len(files)} files walked")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
