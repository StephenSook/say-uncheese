"""Proves the live-marker rule: under CI a live test fails, never skips."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

LIVE_TEST = """
import pytest

@pytest.mark.live
def test_needs_gateway():
    assert True
"""


def _run(tmp_path, env_extra):
    shutil.copy(ROOT / "conftest.py", tmp_path / "conftest.py")
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_live.py").write_text(LIVE_TEST)
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "SAY_UNCHEESE_LIVE")}
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_live_test_fails_in_ci_without_live_env(tmp_path):
    result = _run(tmp_path, {"CI": "true"})
    assert result.returncode != 0
    assert "live test collected in a CI job" in result.stdout


def test_live_test_runs_when_job_declares_live_env(tmp_path):
    result = _run(tmp_path, {"CI": "true", "SAY_UNCHEESE_LIVE": "1"})
    assert result.returncode == 0, result.stdout
    assert "1 passed" in result.stdout


def test_live_test_runs_locally(tmp_path):
    result = _run(tmp_path, {})
    assert result.returncode == 0, result.stdout
