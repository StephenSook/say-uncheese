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
# The draft was corrected, and set to the plan's thirty runs, before the first visit.
FROZEN = "490d88176f1ddc30233b048c398cabf8e722789d758c8d2183ef8ce84b2cdf07"


def test_hashes():
    expected = "".join(
        f"{sha256((ROOT / name).read_bytes()).hexdigest()}  {name}\n" for name in PLAN
    )
    assert expected.startswith(FROZEN + "  eval/PREREG.md")
    assert (ROOT / HASHES).read_bytes() == expected.encode()


def test_cases():
    cases = json.loads((ROOT / PLAN[1]).read_bytes())
    assert len(cases) == 30
    assert Counter(cases) == {"downloading": 10, "one-out": 10, "all-made": 10}
    # Each case runs once in every block of three, so no case waits for the end.
    assert all(sorted(cases[i : i + 3]) == sorted(set(cases)) for i in range(0, 30, 3))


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


@pytest.mark.parametrize("args", [("31",), ("1", "31"), ("0",), ("30", "29")])
def test_wrapper_refuses_attempts_outside_the_plan(args):
    result = subprocess.run(
        ["bash", "deploy/run_takeback.sh", "fixture", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 2
