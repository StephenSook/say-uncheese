"""Workflow downloads check a hash kept in the repo and never ask the GitHub API.

Runners share addresses, so a call to api.github.com without a token can be refused
with HTTP 403 by the rate limit. The Wasmtime step did that twice in a row on main.
"""

import re
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
PARITY = WORKFLOWS / "parity.yml"
DIGEST = re.compile(r"^\s*digest=[0-9a-f]{64}$", re.M)


def runs(path):
    for job in yaml.safe_load(path.read_text())["jobs"].values():
        for step in job.get("steps", []):
            yield step.get("name", ""), step.get("run", "")


def test_no_workflow_step_calls_the_github_api():
    paths = sorted(WORKFLOWS.glob("*.yml"))
    assert len(paths) >= 5, paths
    calls = [(p.name, name) for p in paths for name, run in runs(p) if "api.github.com" in run]
    assert not calls, calls


def test_the_wasmtime_archive_is_checked_against_a_hash_in_the_repo():
    steps = [run for name, run in runs(PARITY) if "wasmtime" in run and "curl" in run]
    assert len(steps) == 1, steps
    assert DIGEST.search(steps[0]), "pin the archive's SHA-256 in the step"
    assert "sha256sum --check" in steps[0]
