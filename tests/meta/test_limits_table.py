import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_limits_table.py"


def run(*args):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True, cwd=ROOT
    )


def test_the_limits_table_passes():
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert ", 0 problems" in result.stdout
    assert "check_limits_table: 0 services" not in result.stdout


def test_the_check_fails_on_each_planted_fault():
    result = run("--selftest")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "5 planted faults, 0 problems" in result.stdout


def test_a_table_with_a_missing_service_fails(tmp_path):
    table = (ROOT / "docs" / "LIMITS.md").read_text(encoding="utf-8")
    row = next(line for line in table.splitlines() if line.startswith("| Requesty |"))
    broken = tmp_path / "LIMITS.md"
    broken.write_text(table.replace(row + "\n", ""), encoding="utf-8")
    result = run("--table", str(broken))
    assert result.returncode == 1
    assert "Requesty: no row" in result.stdout
