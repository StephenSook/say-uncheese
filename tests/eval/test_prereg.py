"""Keep the plan and order fixed once there is a visit."""

import json
import os
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLAN = ("eval/PREREG.md", "eval/takeback_cases.json")
HASHES = "eval/PREREG.sha256"
# The draft was corrected before the first visit.
FROZEN = "321f173f8b003d8551b42c406cae96c6b875b212675a2e1861d211aec321af37"


def test_hashes():
    expected = "".join(
        f"{sha256((ROOT / name).read_bytes()).hexdigest()}  {name}\n" for name in PLAN
    )
    assert expected.startswith(FROZEN + "  eval/PREREG.md")
    assert (ROOT / HASHES).read_bytes() == expected.encode()


def test_cases():
    cases = json.loads((ROOT / PLAN[1]).read_bytes())
    assert len(cases) == 12
    assert Counter(cases) == {"downloading": 4, "one-out": 4, "all-made": 4}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def test_original_plan():
    parent = ROOT / "evidence/takeback"
    if not parent.exists() or not any(p.is_dir() for p in parent.iterdir()):
        return
    if git("rev-parse", "--is-shallow-repository").strip() == b"true":
        message = "Need full Git history to check the first take-back plan"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    additions = git("log", "--reverse", "-S", FROZEN, "--format=%H", "--", HASHES)
    assert additions, "Missing the commit that added the plan hashes"
    first = additions.splitlines()[0].decode()
    for name in PLAN:
        assert (ROOT / name).read_bytes() == git("show", f"{first}:{name}")
