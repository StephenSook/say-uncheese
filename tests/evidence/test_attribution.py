"""Exercise the same source files and record shapes that the broker saves."""

import json
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

from services.evidence.attribution import attribute
from services.evidence.collector import collect
from services.evidence.receipts import build_chain

FIXTURES = Path(__file__).parent / "fixtures"
SCRIPT = Path("services/evidence/attribution.py").resolve()


def attempt(root, helper, *, retry=False, box=None):
    folder = root / "attempts" / helper
    folder.mkdir(parents=True)
    job = json.loads((FIXTURES / "job.json").read_text())
    job["helper_id"] = helper
    job["job_id"] = "job-" + helper
    (folder / "job.json").write_text(json.dumps(job))
    summary = json.loads((FIXTURES / "summary.json").read_text())
    summary["job_id"] = job["job_id"]
    if box:
        summary["sandbox"] = box
    (folder / "summary.json").write_text(json.dumps(summary))
    transcript = (FIXTURES / "transcript.jsonl").read_text().splitlines()
    start = 6 if retry else 2
    call = "\n".join(transcript[start : start + 2]).replace("lp13-60598", job["job_id"])
    (folder / "transcript.jsonl").write_text(call + "\n")
    events = json.loads((FIXTURES / "ocsf-events.json").read_text())
    logs = (FIXTURES / "sandbox-logs.txt").read_text().splitlines()
    (folder / "ocsf-events.json").write_text(json.dumps(events[2:4] if retry else events[:1]))
    (folder / "sandbox-logs.txt").write_text("\n".join(logs[5:] if retry else logs[:1]) + "\n")
    return folder


def check(folder, *, isolated=False):
    args = ["-I", SCRIPT] if isolated else ["-m", "services.evidence.attribution"]
    return subprocess.run(
        [sys.executable, "-B", *args, folder, "--check"], capture_output=True, text=True
    )


def test_two_helpers_and_each_mirror_once(tmp_path):
    a = attempt(tmp_path, "a")
    b = attempt(tmp_path, "b", retry=True)
    record = collect(a) + collect(b)
    before = deepcopy(record)
    lines = attribute(record)
    assert record == before
    assert len(lines) == 6
    assert all(line.outcome == "attributed" for line in lines)
    assert {(line.helper_id, line.source) for line in lines} == {
        (helper, f"{name}:{i}")
        for helper, count in [("a", 1), ("b", 2)]
        for name in ("ocsf-events.json", "sandbox-logs.txt")
        for i in range(1, count + 1)
    }
    result = check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "helper a=2" in result.stdout and "helper b=4" in result.stdout
    assert "attributed=6 routine=0 no_match=0 ambiguous=0" in result.stdout


def test_overlapping_helpers_cannot_share_a_window(tmp_path):
    a = attempt(tmp_path, "a")
    b = attempt(tmp_path, "b")
    lines = attribute(collect(a) + collect(b))
    assert len(lines) == 4
    assert all(line.outcome == "ambiguous" and line.helper_id is None for line in lines)
    result = check(tmp_path)
    assert result.returncode == 1
    assert "ambiguous=4" in result.stdout


def test_collector_overlap_gap_does_not_count_as_a_third_line(tmp_path):
    folder = attempt(tmp_path, "a", box="box-a")
    path = folder / "transcript.jsonl"
    call = path.read_text()
    path.write_text(call + call.replace("call_dnzg19yj", "parallel"))
    rows = collect(folder)
    assert any(r.get("gap") == "overlapping_calls" for r in rows)
    assert [line.outcome for line in attribute(rows)] == ["ambiguous", "ambiguous"]


def test_saved_excerpt_cannot_borrow_another_helpers_call(tmp_path):
    # The saved core scene keeps only selected calls. Identical source names
    # and call IDs in another attempt do not restore a call left out of this one.
    a = collect(attempt(tmp_path, "a"))
    b = collect(attempt(tmp_path, "b"))
    excerpt = [row for row in a if row["layer"] != "agent"]
    lines = attribute(excerpt + b)
    assert [line.outcome for line in lines] == ["no_match"] * 2 + ["attributed"] * 2


def test_invalid_array_cannot_pass_on_a_valid_prefix(tmp_path):
    folder = attempt(tmp_path, "a")
    path = folder / "ocsf-events.json"
    path.write_text(path.read_text() + " broken")
    assert check(folder).returncode == 1


def test_routine_and_no_match(tmp_path):
    folder = attempt(tmp_path, "a")
    (folder / "transcript.jsonl").write_text("")
    log = folder / "sandbox-logs.txt"
    routine = (FIXTURES / "sandbox-routine.txt").read_text().splitlines()[0]
    log.write_text(log.read_text() + routine + "\n" + routine + " connection\n")
    lines = attribute(collect(folder))
    assert len(lines) == 4
    assert all(line.helper_id is None for line in lines)
    assert {line.source: line.outcome for line in lines} == {
        "ocsf-events.json:1": "no_match",
        "sandbox-logs.txt:1": "no_match",
        "sandbox-logs.txt:2": "routine",
        "sandbox-logs.txt:3": "no_match",
    }
    result = check(folder, isolated=True)
    assert result.returncode == 1
    assert "attributed=0 routine=1 no_match=3 ambiguous=0" in result.stdout


def test_whole_excerpt_keeps_access_join_and_unjoined_gateway_line(tmp_path):
    folder = shutil.copytree(FIXTURES, tmp_path / "excerpt")
    rows = collect(folder)
    lines = attribute(rows)
    by_source = {line.source: line for line in lines}
    assert len(lines) == len(by_source) == 12
    assert by_source["sandbox-logs.txt:3"].helper_id == "helper-a"
    assert by_source["sandbox-logs.txt:4"].outcome == "no_match"
    assert by_source["ocsf-events.json:5"].outcome == "no_match"
    assert by_source["sandbox-logs.txt:5"].outcome == "no_match"


def test_sandbox_identity_and_conflicts(tmp_path):
    a = attempt(tmp_path, "a", box="shared")
    (a / "transcript.jsonl").write_text("")
    lines = attribute(collect(a))
    assert [line.helper_id for line in lines] == ["a", "a"]
    b = attempt(tmp_path, "b", box="shared")
    assert [line.outcome for line in attribute(collect(a) + collect(b))] == ["ambiguous"] * 4
    path = a / "ocsf-events.json"
    events = json.loads(path.read_text())
    events[0]["helper_id"] = "other"
    path.write_text(json.dumps(events))
    assert [line.outcome for line in attribute(collect(a))] == ["ambiguous"] * 2


def test_shared_gateway_needs_the_request_join_and_a_bound_sandbox(tmp_path):
    a = attempt(tmp_path, "a", box="box-a")
    b = attempt(tmp_path, "b", retry=True, box="box-b")
    gateway = shutil.copytree(FIXTURES / "gateway", tmp_path / "gateway")
    (gateway / "gateway.log.txt").rename(gateway / "gateway.log")
    path = gateway / "decisions.jsonl"
    decision = json.loads(path.read_text())

    def request():
        lines = attribute(collect(a, gateway) + collect(b))
        (line,) = [line for line in lines if line.source == "gateway-ocsf.jsonl:1"]
        return line

    assert request().outcome == "no_match"
    decision["sandbox"] = "box-b"
    path.write_text(json.dumps(decision))
    assert request().helper_id == "b"
    result = check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "helper b=5" in result.stdout and "attributed=7" in result.stdout
    extra = attempt(tmp_path / "other", "b", box="second-box")
    lines = attribute(collect(a, gateway) + collect(b) + collect(extra))
    (api,) = [line for line in lines if line.source == "gateway-ocsf.jsonl:1"]
    assert api.outcome == "ambiguous" and api.helper_id is None
    (gateway / "gateway.log").write_text("")
    assert request().outcome == "no_match"
    assert check(tmp_path).returncode == 1


def test_saved_run_and_empty_input(tmp_path):
    assert check(tmp_path).returncode != 0
    rows = collect(attempt(tmp_path / "raw", "a"))
    chain = build_chain(rows)
    (tmp_path / "records.json").write_text(json.dumps(chain))
    (tmp_path / "HEAD").write_text(chain[-1]["hash"] + "\n")
    result = check(tmp_path, isolated=True)
    assert result.returncode == 0, result.stderr
    assert "attributed=2" in result.stdout
    (tmp_path / "HEAD").write_text("0" * 64 + "\n")
    assert check(tmp_path).returncode != 0


def test_documented_check():
    assert "services/evidence/attribution.py <dir> --check" in Path("docs/EVIDENCE.md").read_text()
