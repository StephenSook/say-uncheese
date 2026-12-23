"""Exercise the facts command on a small table and local evidence."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/facts.py"
FACTS = (
    b"# Facts\r\n\r\n## Facts\r\n"
    b"| id | value | tag | source | at | note |\r\n"
    b"|---|---|---|---|---|---|\r\n"
    b"| F01 |  42\t| MEASURED | `run.json` | `/rows/0/count` | 42 \\| 7 |  \r\n"
    b"| F02 | 42 | ESTIMATE | method | | keep 42 |\n"
    b"| F03 |`Ready`| MEASURED | `status.json` | `/phase` | Ready |\r\n"
    b"## Notes\n| F01 | 42 | MEASURED | elsewhere | | untouched |"
)


def run(root, mode):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, mode], cwd=root, capture_output=True, text=True
    )


def test_check_and_write_preserve_every_other_byte(tmp_path):
    facts = tmp_path / "FACTS.md"
    facts.write_bytes(FACTS)
    (tmp_path / "run.json").write_text('{"rows": [{"count": 42}]}')
    (tmp_path / "status.json").write_text('{"phase": "Ready"}')
    result = run(tmp_path, "--check")
    assert result.returncode == 0, result.stderr

    stale = FACTS.replace(b"  42\t", b"  9\t").replace(b"`Ready`", b"`Old`")
    facts.write_bytes(stale)
    result = run(tmp_path, "--check")
    assert result.returncode == 1
    assert "F01" in result.stderr and "F03" in result.stderr
    assert facts.read_bytes() == stale

    result = run(tmp_path, "--write")
    assert result.returncode == 0, result.stderr
    assert facts.read_bytes() == FACTS
    assert run(tmp_path, "--check").returncode == 0


@pytest.mark.parametrize("mode", ["--check", "--write"])
@pytest.mark.parametrize("source", [None, "{}", "invalid JSON"])
def test_unreadable_evidence_prevents_partial_updates(tmp_path, mode, source):
    facts = tmp_path / "FACTS.md"
    facts.write_bytes(FACTS)
    count = 42 if mode == "--check" else 7
    (tmp_path / "run.json").write_text(json.dumps({"rows": [{"count": count}]}))
    if source is not None:
        (tmp_path / "status.json").write_text(source)
    result = run(tmp_path, mode)
    assert result.returncode == 1
    assert "F03" in result.stderr and "status.json" in result.stderr
    assert facts.read_bytes() == FACTS


def test_no_measured_values_is_not_a_pass(tmp_path):
    (tmp_path / "FACTS.md").write_bytes(FACTS.replace(b"MEASURED", b"ESTIMATE"))
    result = run(tmp_path, "--check")
    assert result.returncode == 1
    assert "no MEASURED values" in result.stderr


DIFF_FACTS = (
    b"# Facts\n\n## Facts\n"
    b"| id | value | tag | source | at | note |\n"
    b"|---|---|---|---|---|---|\n"
    b"| F01 | 6479 | MEASURED | `records.json` | `/1/time_ms - /0/time_ms` | elapsed |\n"
)


@pytest.mark.parametrize(
    ("value", "records", "code"),
    [
        (b"6479", [{"time_ms": 1000}, {"time_ms": 7479}], 0),
        (b"6480", [{"time_ms": 1000}, {"time_ms": 7479}], 1),
        (b"6479", [{"time_ms": "1000"}, {"time_ms": 7479}], 1),
        (b"6479", [{"time_ms": True}, {"time_ms": 7479}], 1),
    ],
)
def test_difference_of_two_pointers(tmp_path, value, records, code):
    (tmp_path / "FACTS.md").write_bytes(DIFF_FACTS.replace(b"| 6479 |", b"| " + value + b" |"))
    (tmp_path / "records.json").write_text(json.dumps(records))
    result = run(tmp_path, "--check")
    assert result.returncode == code, result.stderr


def test_indented_row_is_checked(tmp_path):
    indented = DIFF_FACTS.replace(b"| F01 | 6479", b"  | F01 | 6480")
    (tmp_path / "FACTS.md").write_bytes(indented)
    (tmp_path / "records.json").write_text(json.dumps([{"time_ms": 1000}, {"time_ms": 7479}]))
    result = run(tmp_path, "--check")
    assert result.returncode == 1
    assert "F01" in result.stderr
    assert run(tmp_path, "--write").returncode == 0
    assert b"  | F01 | 6479 |" in (tmp_path / "FACTS.md").read_bytes()
    assert not (tmp_path / "FACTS.md.tmp").exists()
