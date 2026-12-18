"""ci_verdict goes red on every false-green shape and green only on a complete run."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci_verdict.py"
sys.path.insert(0, str(ROOT / "scripts"))
import ci_verdict  # noqa: E402

EXPECTED = ci_verdict.expected_job_names()


def runs(overrides=None, drop=None):
    result = []
    for name in EXPECTED:
        if name == drop:
            continue
        conclusion = "skipped" if name in ci_verdict.PR_ONLY_JOBS else "success"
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
    name = next(n for n in EXPECTED if n not in ci_verdict.PR_ONLY_JOBS)
    result = run_cli(tmp_path, runs({name: "skipped"}), 1)
    assert result.returncode == 1


def test_red_when_no_push_run_exists(tmp_path):
    result = run_cli(tmp_path, runs(), 0)
    assert result.returncode == 1
    assert "no push-event run" in result.stderr


def test_red_when_nothing_ran(tmp_path):
    result = run_cli(tmp_path, [], 1)
    assert result.returncode == 1
