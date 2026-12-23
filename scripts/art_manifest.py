"""Check art/MANIFEST.json, a list of rows with repository-relative paths."""

import argparse
import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path

MANIFEST = Path("art/MANIFEST.json")
WEB_ART = Path("web/public/art")
WEB_ART_TYPES = (".webp", ".png", ".svg")


def validate(row, number):
    if not isinstance(row, dict):
        raise ValueError(f"row {number}: expected an object")
    for field in ("path", "model", "licence", "sha256", "prompt_sha256", "date"):
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise ValueError(f"row {number}: missing {field}")
    for field in ("sha256", "prompt_sha256"):
        if not re.fullmatch("[0-9a-fA-F]{64}", row[field]):
            raise ValueError(f"row {number}: invalid {field}")
    credits = row.get("credits")
    if type(credits) not in (int, float) or not math.isfinite(credits):
        raise ValueError(f"row {number}: invalid credits")
    try:
        if date.fromisoformat(row["date"]).isoformat() != row["date"]:
            raise ValueError
    except ValueError:
        raise ValueError(f"row {number}: invalid date") from None
    path = Path(row["path"])
    if path.is_absolute() or ".." in path.parts or path == MANIFEST:
        raise ValueError(f"row {number}: invalid path")
    return path


def inventory(paths):
    rows = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else []
    if not isinstance(rows, list):
        raise ValueError("expected a list of rows")
    expected = {}
    for number, row in enumerate(rows, 1):
        path = validate(row, number)
        if path in expected:
            raise ValueError(f"{path}: duplicate row")
        expected[path] = row["sha256"].lower()

    files = set()
    for path in paths or [MANIFEST.parent]:
        if not path.exists() and paths:
            raise ValueError(f"{path}: no file")
        candidates = path.rglob("*") if path.is_dir() else [path]
        for candidate in candidates:
            if candidate.is_file() and candidate != MANIFEST:
                files.add(candidate)
    if not paths:
        # The web app also loads art from here (web/src/app/art.ts), so it needs rows too.
        for suffix in WEB_ART_TYPES:
            files.update(p for p in WEB_ART.glob(f"*{suffix}") if p.is_file())
    for name in expected:
        if not name.is_file():
            raise ValueError(f"{name}: no file")
        if not paths and name not in files:
            raise ValueError(f"{name}: outside art")
    for name in sorted(files):
        if name not in expected:
            raise ValueError(f"{name}: no row")
        with name.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected[name]:
                raise ValueError(f"{name}: sha256 hash differs")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="print only the count on success")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    try:
        files = inventory([p.absolute().relative_to(Path.cwd()) for p in args.paths])
    except (OSError, ValueError, OverflowError) as error:
        raise SystemExit(f"art manifest: {error}") from None
    if not args.check:
        for name in sorted(files):
            print(name)
    where = ", ".join(str(p) for p in args.paths) or f"{MANIFEST.parent}/ and {WEB_ART}/"
    print(f"art manifest: {len(files)} files checked in {where}")


if __name__ == "__main__":
    main()
