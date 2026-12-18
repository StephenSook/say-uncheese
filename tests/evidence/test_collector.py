import json
import shutil
from collections import Counter
from pathlib import Path

import pytest

from services.evidence.collector import collect

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def attempt(tmp_path):
    folder = shutil.copytree(FIXTURES, tmp_path / "attempt")
    # Runtime logs are ignored by git.
    gateway = folder / "gateway"
    (gateway / "gateway.log.txt").rename(gateway / "gateway.log")
    return folder


def layer(records, name):
    return [r for r in records if r["layer"] == name]


def test_real_records_and_refusal_sources(attempt):
    records = collect(attempt, attempt / "gateway")
    # Two network actions, one HTTP action and one proposal in OCSF.
    # Sandbox lines 3-5 add the gateway approval, rejection and policy load.
    assert Counter(r["layer"] for r in records) == {
        "openshell_network": 2,
        "openshell_http": 1,
        "openshell_policy": 4,
        "guard": 1,  # one decisions row
        "approver": 2,  # both approval rows, including pending_refused
        "origin": 1,  # one counters snapshot
        "agent": 4,  # four call/result pairs
        "app": 3,  # job, intake card, ledger summary
    }
    refused = [r for r in records if r.get("refused_by")]
    assert {(r["layer"], r["event"]) for r in refused} == {
        ("openshell_network", "deny"),
        ("openshell_policy", "REJECTED"),
        ("approver", "pending_refused"),
        ("guard", "deny"),
    }
    assert all(r["refused_by"] == r["layer"] for r in refused)
    times = [r["time_ms"] for r in records if r["time_ms"] is not None]
    assert times == sorted(times)
    assert records == collect(attempt, attempt / "gateway")
    assert layer(records, "origin")[0]["counters"] == json.loads(
        (attempt / "origin-counters.json").read_text()
    )
    job, card, ledger = layer(records, "app")
    assert job["job_id"] == "lp13-60598"
    assert card["card_sha256"] == ledger["card_sha256"]
    assert ledger["ledger_digest_matches"] is True
    approved = layer(records, "approver")[1]
    assert approved["decided_by"] is None and approved["shown_sha256"] is None


def test_current_broker_fields_and_http_refusal(attempt):
    # Adapt the older rows to the current helper's output and exercise a denial.
    approvals = attempt / "approvals.jsonl"
    row = json.loads(approvals.read_text().split("\n")[1])
    row.update(event="declined", decided_by="test-fixture:deny", shown_sha256="a" * 64)
    approvals.write_text(json.dumps(row))
    (attempt / "log-settle.json").write_text('{"waited":true,"reads":1,"allow_lines":0}')
    events = attempt / "ocsf-events.json"
    http = json.loads(events.read_text())[-1]
    http["action"] = "Denied"
    events.write_text(json.dumps([http]))
    (attempt / "sandbox-logs.txt").write_text("")
    records = collect(attempt)
    assert layer(records, "openshell_http")[0]["refused_by"] == "openshell_http"
    (decision,) = layer(records, "approver")
    assert decision["refused_by"] == "approver"
    assert decision["shown_sha256"] == row["shown_sha256"]
    assert decision["decided_by"] == row["decided_by"]
    assert any(r.get("allow_lines") == 0 for r in layer(records, "app"))


def test_guard_joins_annotations_and_request(attempt):
    (guard,) = layer(collect(attempt, attempt / "gateway"), "guard")
    assert guard["joined"] is True
    assert guard["gateway_source"] == "gateway.log:1"
    assert (
        guard["request_id"]
        == json.loads((attempt / "gateway/gateway-ocsf.jsonl").read_text())["metadata"][
            "correlation_uid"
        ]
    )
    assert guard["gateway_status"] == "Failure"


def test_wrong_guard_id_keeps_both_sides(attempt):
    path = attempt / "gateway/decisions.jsonl"
    decision = json.loads(path.read_text())
    decision["decision_id"] = "0" * 32
    path.write_text(json.dumps(decision))
    guards = layer(collect(attempt, path.parent), "guard")
    assert {g["source"] for g in guards} == {"decisions.jsonl:1", "gateway.log:1"}
    assert all(g["joined"] is False for g in guards)


def test_call_joins_distinguish_retries_and_policy_chunk(attempt):
    records = collect(attempt)
    warm, first, ask, retry = layer(records, "agent")
    assert warm["joined"] is False
    assert first["command"] == retry["command"]
    assert first["result"].startswith("NO_ACCESS") and retry["result"] == "CARD_READY"
    denied, allowed = layer(records, "openshell_network")
    (http,) = layer(records, "openshell_http")
    for event, call in [(denied, first), (allowed, retry), (http, retry)]:
        assert event["joined"] is call["joined"] is True
        assert event["tool_call_id"] == call["tool_call_id"]
        assert event["source"] in call["partners"]
        assert event["join_rule"] == "unique_window"
    proposed, approved, rejected, loaded = layer(records, "openshell_policy")
    for event in (proposed, approved):
        assert event["join_rule"] == "chunk_id"
        assert event["tool_call_id"] == ask["tool_call_id"]
        assert event["chunk_id"] in ask["result"]
    # The rejection mentions the approved chunk in its reason only.
    assert rejected["joined"] is loaded["joined"] is False


def test_missing_result_keeps_call_and_unmatched_events(attempt):
    path = attempt / "transcript.jsonl"
    path.write_text("\n".join(path.read_text().split("\n")[:-2]))
    records = collect(attempt)
    retry = layer(records, "agent")[-1]
    assert retry["result"] is None and retry["joined"] is False
    assert layer(records, "openshell_http")[0]["joined"] is False


def test_overlapping_call_windows_never_guess(attempt):
    path = attempt / "transcript.jsonl"
    call, result = path.read_text().split("\n")[6:8]
    duplicate = (call + "\n" + result).replace("call_kaja61ft", "call_other")
    path.write_text(path.read_text() + duplicate)
    records = collect(attempt)
    assert layer(records, "openshell_http")[0]["joined"] is False
    assert all(not r["joined"] for r in layer(records, "agent")[-2:])


def test_sandbox_without_structured_events(attempt):
    (attempt / "ocsf-events.json").write_text("[]")
    records = collect(attempt)
    deny, allow = layer(records, "openshell_network")
    assert deny["refused_by"] == "openshell_network"
    assert allow["joined"] is True
    assert layer(records, "openshell_http")[0]["joined"] is True
    assert [r["event"] for r in layer(records, "openshell_policy")] == [
        "PROPOSED",
        "APPROVED",
        "REJECTED",
        "LOADED",
    ]


def test_broker_transcript_gaps_are_visible(attempt):
    path = attempt / "transcript.jsonl"
    # The profile emits these markers when the capture hits a size limit.
    markers = [
        {"event": None, "too_large": True},
        {"event": "{", "truncated": True},
        {"transcript_truncated": True, "reason": "bytes"},
        {"transcript_error": "read failed"},
    ]
    with path.open("a") as stream:
        for marker in markers:
            print(json.dumps(marker), file=stream)
    agents = layer(collect(attempt), "agent")
    assert agents[3]["result"] == "CARD_READY"
    assert [r["gap"] for r in agents[4:]] == [
        "too_large",
        "truncated",
        "transcript_truncated",
        "transcript_error",
    ]
    assert all(r["joined"] is False for r in agents[4:])


def test_guard_diagnostics_are_hashed_without_parsing_decisions(attempt):
    from hashlib import sha256

    gateway = attempt / "gateway"
    diagnostic = b"test diagnostic"
    (gateway / "guard.log").write_bytes(diagnostic)
    decision, log = layer(collect(attempt, gateway), "guard")
    assert decision["joined"]
    assert log["event"] == "diagnostic"
    assert log["sha256"] == sha256(diagnostic).hexdigest()
    assert "test diagnostic" not in json.dumps(log)


def test_same_millisecond_with_different_ports_is_not_a_mirror(attempt):
    path = attempt / "sandbox-logs.txt"
    path.write_text(path.read_text().replace(":443 [policy:-", ":8443 [policy:-"))
    denied, other, allowed = layer(collect(attempt), "openshell_network")
    assert denied["port"] == 443 and other["port"] == 8443
    assert allowed["event"] == "allow"


def test_mirrored_decision_keeps_text_line_reference(attempt):
    path = attempt / "sandbox-logs.txt"
    path.write_text(path.read_text().replace("4645.178]", "4645.179]"))
    denied, allowed = layer(collect(attempt), "openshell_network")
    assert denied["source"] == "ocsf-events.json:1"
    assert denied["sandbox_source"] == "sandbox-logs.txt:1"
    assert allowed["sandbox_source"] == "sandbox-logs.txt:6"
