"""Check the unit filter on real test modules without setting up any fixtures."""

import re
import subprocess
import sys
from pathlib import Path


def test_unit_run_deselects_live_tests():
    unit = "tests/meta/test_live_rule.py"
    live = "tests/live/test_landlock_control.py"
    pytest = [sys.executable, "-B", "-m", "pytest", "-q", "--collect-only"]
    result = subprocess.run(
        [*pytest, "-m", "not live", unit, live],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{unit}::" in result.stdout and f"{live}::" not in result.stdout
    count = re.search(r"(\d+) deselected\b", result.stdout)
    assert count and int(count[1]) > 0, result.stdout
