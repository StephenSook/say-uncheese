"""The Python job fetches every tracked crate before its tests, so no test needs the network."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
FETCH = (
    "for manifest in $(git ls-files '*Cargo.toml'); "
    'do cargo fetch --locked --manifest-path "$manifest"; done'
)


def python_steps():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    return [step.get("run", "").strip() for step in workflow["jobs"]["python"]["steps"]]


def test_the_python_job_fetches_every_crate_before_its_tests():
    runs = python_steps()
    fetches = [i for i, run in enumerate(runs) if "cargo fetch" in run]
    tests = [i for i, run in enumerate(runs) if "pytest" in run and '"not live"' in run]
    assert len(fetches) == 1 and len(tests) == 1
    assert runs[fetches[0]] == FETCH
    assert fetches[0] < tests[0]


def test_the_fetch_loop_sees_the_card_worker():
    listed = subprocess.run(
        ["git", "ls-files", "*Cargo.toml"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    assert "sandbox/card-worker/Cargo.toml" in listed
