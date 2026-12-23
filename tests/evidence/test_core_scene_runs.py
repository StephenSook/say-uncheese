"""The core scene README lists every live run that did not pass, and its counts match."""

import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "evidence/core-scene"
README = FOLDER / "README.md"
RECORDS = FOLDER / "deploy-runs.jsonl"
FIRST_PASS = "20261220T183704.521677Z"
ROW = re.compile(r"^\| (\d+) \| (\d{4}-\d\d-\d\d \d\d:\d\d) \| ([0-9a-f]{7}) \| (\w+) \| (.+) \|$")


def records():
    rows = [json.loads(line) for line in RECORDS.read_text().splitlines()]
    assert rows, "no run records"
    return rows


def later_section():
    text = README.read_text()
    head = "\n## Every run after the first pass\n"
    assert text.count(head) == 1
    return text.split(head, 1)[1]


def stamp(run_id):
    return f"{run_id[0:4]}-{run_id[4:6]}-{run_id[6:8]} {run_id[9:11]}:{run_id[11:13]}"


def test_records_are_later_runs_in_order():
    rows = records()
    ids = [row["run_id"] for row in rows]
    assert ids == sorted(set(ids)), "run ids must be unique and in order"
    assert ids[0] > FIRST_PASS
    for row in rows:
        assert row["scenario"] == "core-scene"
        assert re.fullmatch(r"[0-9a-f]{40}", row["build"])
        assert row["outcome"] in {"pass", "fail", "timeout"}
        assert ("error" in row) == (row["outcome"] != "pass")


def test_readme_counts_match_records():
    rows = records()
    count = Counter(row["outcome"] for row in rows)
    section = later_section()
    expected = (
        f"I ran the same test {len(rows)} more times on the live site, "
        f"from {stamp(rows[0]['run_id'])} to {stamp(rows[-1]['run_id'])} UTC. "
        f"{count['pass']} passed, {count['fail']} failed and {count['timeout']} timed out."
    )
    assert expected in section
    # The records keep only "Refused", so the incomplete take-backs are counted from the table.
    table = [line for line in section.splitlines() if ROW.match(line)]
    incomplete = sum("the take-back reported incomplete" in line for line in table)
    assert incomplete > 0
    assert f"In {incomplete} of them the take-back reported incomplete." in section


def test_every_run_that_did_not_pass_has_one_row():
    rows = records()
    table = [ROW.match(line) for line in later_section().splitlines()]
    table = [match for match in table if match]
    failed = [(n, row) for n, row in enumerate(rows, start=21) if row["outcome"] != "pass"]
    assert len(table) == len(failed) > 0
    for match, (number, row) in zip(table, failed, strict=True):
        assert int(match[1]) == number
        assert match[2] == stamp(row["run_id"])
        assert match[3] == row["build"][:7]
        assert match[4] == row["outcome"]
        assert match[5].strip()
