"""ci_verdict goes red on every false-green shape and green only on a complete run."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci_verdict.py"
sys.path.insert(0, str(ROOT / "scripts"))
import ci_verdict  # noqa: E402

JOBS = ci_verdict.push_jobs()
EXPECTED = ci_verdict.expected_job_names()
SKIPPED_ON_PUSH = {job.name for job in JOBS if job.may_skip}


def runs(overrides=None, drop=None):
    result = []
    for name in EXPECTED:
        if name == drop:
            continue
        conclusion = "skipped" if name in SKIPPED_ON_PUSH else "success"
        result.append({"name": name, "status": "completed", "conclusion": conclusion})
    for name, conclusion in (overrides or {}).items():
        for r in result:
            if r["name"] == name:
                r["conclusion"] = conclusion
    return result


def run_cli(tmp_path, check_runs, push_runs):
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps({"check_runs": check_runs, "push_runs": push_runs}))
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "deadbeefcafe"],
        env={"CI_VERDICT_FIXTURE": str(fixture), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_reads_at_least_five_jobs_from_ci_yml():
    assert len(EXPECTED) >= 5


def test_green_when_every_job_succeeded(tmp_path):
    result = run_cli(tmp_path, runs(), 1)
    assert result.returncode == 0, result.stderr
    assert "GREEN" in result.stdout


def test_red_when_a_job_is_missing(tmp_path):
    result = run_cli(tmp_path, runs(drop=EXPECTED[0]), 1)
    assert result.returncode == 1
    assert "missing job" in result.stderr


def test_red_when_a_job_failed(tmp_path):
    result = run_cli(tmp_path, runs({EXPECTED[0]: "failure"}), 1)
    assert result.returncode == 1


def test_red_when_a_non_pr_job_was_skipped(tmp_path):
    name = next(n for n in EXPECTED if n not in SKIPPED_ON_PUSH)
    result = run_cli(tmp_path, runs({name: "skipped"}), 1)
    assert result.returncode == 1


def test_red_when_no_push_run_exists(tmp_path):
    result = run_cli(tmp_path, runs(), 0)
    assert result.returncode == 1
    assert "no push-event run" in result.stderr


def test_red_when_nothing_ran(tmp_path):
    result = run_cli(tmp_path, [], 1)
    assert result.returncode == 1


WORKFLOWS = {
    "ci.yml": """name: ci
on:
  push:
    branches: [main]
  pull_request:
jobs:
  named:
    name: named job
    runs-on: ubuntu-24.04
    steps:
      - name: a step name is not a job name
        run: "true"
  unnamed:
    runs-on: ubuntu-24.04
  pr-only:
    name: pr only
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-24.04
  sharded:
    name: shard ${{ matrix.shard }}
    strategy:
      matrix:
        shard: [1, 2]
    runs-on: ubuntu-24.04
""",
    "manual.yml": """on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:
jobs:
  always:
    if: github.event_name != 'workflow_dispatch'
    runs-on: ubuntu-24.04
  dispatched:
    if: always() && github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-24.04
""",
    "phone.yml": """on:
  push:
    branches: [main]
    paths: ["phone/**"]
jobs:
  phone:
    name: phone build
    runs-on: ubuntu-24.04
""",
    "nightly.yml": """on:
  schedule:
    - cron: "0 0 * * *"
jobs:
  nightly:
    runs-on: ubuntu-24.04
""",
}


def fixture_jobs(tmp_path, monkeypatch):
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    for name, text in WORKFLOWS.items():
        (folder / name).write_text(text)
    monkeypatch.setattr(ci_verdict, "ROOT", tmp_path)
    return {job.name: job for job in ci_verdict.push_jobs()}


def test_reads_every_push_job_by_its_check_run_name(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    want = {"named job", "unnamed", "pr only", "shard 1", "shard 2", "always", "dispatched"}
    assert set(jobs) == want | {"phone build"}
    assert {n for n, j in jobs.items() if j.may_skip} == {"pr only", "dispatched"}
    assert {n for n, j in jobs.items() if j.optional} == {"phone build"}


def test_path_filtered_job_counts_only_when_it_ran(tmp_path, monkeypatch):
    jobs = list(fixture_jobs(tmp_path, monkeypatch).values())
    green = []
    for job in jobs:
        if not job.optional:
            conclusion = "skipped" if job.may_skip else "success"
            green.append({"name": job.name, "status": "completed", "conclusion": conclusion})
    assert ci_verdict.verdict(green, 1, jobs) == []
    failed = green + [{"name": "phone build", "status": "completed", "conclusion": "failure"}]
    assert ci_verdict.verdict(failed, 1, jobs) == ["not green: phone build (failure)"]
    no_unnamed = [r for r in green if r["name"] != "unnamed"]
    assert ci_verdict.verdict(no_unnamed, 1, jobs) == ["missing job: unnamed"]
