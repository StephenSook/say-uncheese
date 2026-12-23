import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_live_records.py"
# Check one chosen saved run, so adding another run under evidence/ never changes these tests.
FOLDER = ROOT / "evidence" / "core-scene" / "20261220T183704.521677Z"
RUN = FOLDER / "run.json"


def run(*args):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True, cwd=ROOT
    )


def test_selftest_plants_stale_wrong_and_future_records():
    result = run("--selftest")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "5 selftests passed" in result.stdout


def test_the_saved_run_passes_with_its_own_build():
    build = json.loads(RUN.read_text(encoding="utf-8"))["build"]
    result = run(str(FOLDER), "--sha", build, "--max-age-hours", "1000000")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "records checked: 1" in result.stdout


def test_the_saved_run_fails_on_a_wrong_build_and_on_age():
    build = json.loads(RUN.read_text(encoding="utf-8"))["build"]
    wrong = run(str(FOLDER), "--sha", "b" * 40, "--max-age-hours", "1000000")
    assert wrong.returncode == 1
    assert "wrong SHA" in wrong.stderr
    stale = run(str(FOLDER), "--sha", build, "--max-age-hours", "1")
    assert stale.returncode == 1
    assert "too old" in stale.stderr
