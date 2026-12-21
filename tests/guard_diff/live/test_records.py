"""Compare saved gateway decisions with the same offline cases."""

import json
from pathlib import Path

import pytest


def check_records(directory, results):
    count = 0
    for path in sorted(directory.glob("*.jsonl")):
        lines = path.read_text().splitlines()
        assert lines, f"Empty record file {path.name}"
        for number, line in enumerate(lines, 1):
            row = json.loads(line)
            key = row["id"]
            where = f"{path.name} line {number}, case {key}"
            assert key in results, where
            assert isinstance(row["log_line"], str) and row["log_line"].strip(), where
            _, guard, answer = results[key]
            expected = {"allows_withdrawn": "deny", "denies_withdrawn": "allow"}
            assert answer["result"] in expected, where
            assert row["gateway"] == guard == expected[answer["result"]], where
            count += 1
    return count


def test_live_records(results):
    print(f"recorded cases={check_records(Path(__file__).parent, results)}")


def test_record_control(tmp_path):
    results = {"case": ({}, "deny", {"result": "allows_withdrawn"})}
    assert check_records(tmp_path, results) == 0
    file = tmp_path / "control.jsonl"
    file.write_text('{"id":"case","gateway":"deny","log_line":"fixture"}\n')
    assert check_records(tmp_path, results) == 1
    file.write_text('{"id":"case","gateway":"allow","log_line":"fixture"}\n')
    with pytest.raises(AssertionError, match="case"):
        check_records(tmp_path, results)
