"""Capture the workshop and judge page, or check a previous set offline."""

import argparse
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = {"landing", "judge", "stopped", "blocked", "cards"}
VISIT = {"drawing", "waiting", "approvals", "take-back", "result", "receipt"}


def origin(value):
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise ValueError("expected a page origin without credentials or a path")
    return value.rstrip("/")


def check(folder, requested=None, visit=False):
    data = json.loads((folder / "index.json").read_text())
    build = data.get("build")
    if not isinstance(build, str) or not build.strip():
        raise ValueError("missing build mark")
    actual = origin(data["origin"])
    if requested and actual != requested:
        raise ValueError("unexpected origin")
    if type(data["visit"]) is not bool or (visit and not data["visit"]):
        raise ValueError("invalid visit flag")
    screens = PUBLIC | VISIT if data["visit"] else PUBLIC
    expected = {(name, width) for name in screens for width in (390, 1440)}
    seen = set()
    for row in data["screens"]:
        name, width = row["screen"], row["width"]
        pair = name, width
        if pair not in expected or pair in seen or row["file"] != f"{name}-{width}.png":
            raise ValueError(f"unexpected still: {pair}")
        path = folder / row["file"]
        content = path.read_bytes()
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"not a PNG: {path}")
        if hashlib.sha256(content).hexdigest() != row["sha256"]:
            raise ValueError(f"hash differs: {path}")
        seen.add(pair)
    if seen != expected:
        raise ValueError(f"missing stills: {sorted(expected - seen)}")
    print(f"{len(seen)} stills checked in {folder}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--origin", type=origin)
    mode.add_argument("--check", type=Path)
    parser.add_argument("--visit", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.check:
        check(args.check, visit=args.visit)
        return
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    folder = (args.out or ROOT / "evidence/stills" / stamp).resolve()
    inside = folder.is_relative_to(ROOT.resolve())
    if inside and subprocess.run(["git", "-C", ROOT, "check-ignore", "-q", folder]).returncode:
        raise ValueError("choose an output folder outside the repo or one git ignores")
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise ValueError("choose an empty output folder")
    subprocess.run(
        ["npx", "--no-install", "playwright", "test", "--config", "tests/stills/capture.config.ts"],
        cwd=ROOT / "web",
        env={
            **os.environ,
            "STILLS_ORIGIN": args.origin,
            "STILLS_OUT": str(folder),
            "STILLS_VISIT": str(int(args.visit)),
        },
        check=True,
    )
    check(folder, args.origin, args.visit)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        subprocess.CalledProcessError,
    ) as error:
        raise SystemExit(f"stills: {error}") from None
