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
    assert "6 planted faults, 0 problems" in result.stdout


def without_row(tmp_path, service):
    table = (ROOT / "docs" / "LIMITS.md").read_text(encoding="utf-8")
    rows = [line for line in table.splitlines() if line.startswith(f"| {service}")]
    assert len(rows) == 1, rows
    broken = tmp_path / "LIMITS.md"
    broken.write_text(table.replace(rows[0] + "\n", ""), encoding="utf-8")
    return run("--table", str(broken))


def test_a_table_with_a_missing_service_fails(tmp_path):
    result = without_row(tmp_path, "Requesty")
    assert result.returncode == 1
    assert "Requesty: no row" in result.stdout


def test_a_table_without_the_certificate_row_fails(tmp_path):
    result = without_row(tmp_path, "Let's Encrypt")
    assert result.returncode == 1
    assert "Let's Encrypt: no row" in result.stdout
