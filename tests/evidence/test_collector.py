import json
import shutil
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from services.evidence import facts
from services.evidence.collector import _events, collect
from services.evidence.receipts import build_chain, verify
from tests.evidence import test_facts as replay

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


def test_picture_policy_in_structured_and_mirrored_decisions(tmp_path):
    net, http = json.loads(json.dumps(replay.NET_EVENTS[2:4]).replace(replay.POLICY, "picture"))
    http.update(action="Denied", message=replay.BLOCK)
    events = tmp_path / "ocsf-events.json"
    events.write_text(json.dumps([replay.CONFIG_LOAD, net, http]))
    for lines in ((), (replay.LOAD, replay.OPEN_PICTURE, replay.DENIED_GET)):
        rows = replay.attempt(tmp_path, *lines)
        assert facts.fetch(rows, **replay.FETCH).status == "denied"
        for name in (facts.NETWORK, facts.HTTP):
            (row,) = layer(rows, name)
            assert row["policy_name"] == "picture"
    conflict = replay.OPEN_PICTURE.replace("picture engine", "other engine")
    rows = replay.attempt(tmp_path, replay.LOAD, conflict, replay.DENIED_GET)
    assert facts.fetch(rows, **replay.FETCH).status == "could_not_check"
    changed = http | {"firewall_rule": http["firewall_rule"] | {"version": "3"}}
    events.write_text(json.dumps([replay.CONFIG_LOAD, net, changed]))
    assert facts.fetch(replay.attempt(tmp_path), **replay.FETCH).status == "could_not_check"
    http.update(action="Allowed", message=replay.NET_EVENTS[3]["message"])
    events.write_text(json.dumps([replay.CONFIG_LOAD, net, http]))
    rows = replay.attempt(
        tmp_path, replay.LOAD, replay.OPEN_PICTURE, replay.ALLOW.replace(replay.POLICY, "picture")
    )
    assert facts.fetch(rows, **replay.FETCH).status == "not_denied"


@pytest.mark.parametrize("case", ["missing", "plain", "http_allow"])
def test_picture_policy_cannot_hide_an_allow(tmp_path, case):
    net, http = json.loads(json.dumps(replay.NET_EVENTS[2:4]).replace(replay.POLICY, "picture"))
    lines = []
    if case == "http_allow":
        # Both say allowed. Only their policy labels differ.
        lines = [replay.LOAD, replay.OPEN_PICTURE, replay.ALLOW]
    else:
        http.update(action="Denied", message=replay.BLOCK)
        if case == "missing":
            net["firewall_rule"] = None
        else:
            net["message"] = net["message"].replace("CONNECT_L7", "CONNECT")
    (tmp_path / "ocsf-events.json").write_text(json.dumps([replay.CONFIG_LOAD, net, http]))
    assert facts.fetch(replay.attempt(tmp_path, *lines), **replay.FETCH).status == "not_denied"


def test_optional_intake_requests(attempt):
    path = attempt / "intake-requests.json"
    assert not any(row["source"].startswith(path.name) for row in collect(attempt))
    fields = dict(
        start_monotonic=1.5,
        method="GET",
        kind="plan",
        job_id="job-1",
        sandbox_match=True,
        status=200,
        duration_ms=0.75,
    )
    stamp = datetime.now().astimezone()
    path.write_text(json.dumps([dict(fields, time=stamp.isoformat(), headers="private")]))
    (row,) = layer(collect(attempt), "intake")
    assert row == dict(
        fields,
        layer="intake",
        event="request",
        source=path.name + ":1",
        time_ms=int(stamp.timestamp() * 1000),
    )


def test_real_records_and_refusal_sources(attempt):
    records = collect(attempt, attempt / "gateway")
    # Two network actions, one HTTP action and one proposal in OCSF.
    # Sandbox lines 3-5 add the gateway approval, rejection and policy load.
    assert Counter(r["layer"] for r in records) == {
        "openshell_network": 2,
        "openshell_http": 1,
        "openshell_policy": 4,
        "evidence": 2,  # missing log-settle.json and guard.log
        "gateway": 1,  # API request
        "guard": 1,  # one decisions row
        "approver": 2,  # both approval rows, including pending_refused
        "origin": 1,  # one counters snapshot
        "agent": 4,  # four call/result pairs
        "app": 3,  # job, intake card, ledger summary
    }
    refused = [r for r in records if r.get("refused_by")]
    assert {(r["layer"], r["event"]) for r in refused} == {
        ("openshell_network", "deny"),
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


def test_snapshot_keeps_close_counts(attempt):
    path = attempt / "origin-counters.json"
    counters = json.loads(path.read_text())
    counters["helpers"]["helper-a"].update(
        requests=4, closed_first="client", closed_client=1, closed_server=1
    )
    path.write_text(json.dumps(counters))
    (snapshot,) = layer(collect(attempt), "origin")
    assert snapshot["counters"] == counters


def test_current_broker_fields_and_http_refusal(attempt):
    # Adapt the older rows to the current helper's output and exercise a denial.
    approvals = attempt / "approvals.jsonl"
    row = json.loads(approvals.read_text().split("\n")[1])
    row.update(event="declined", decided_by="test-fixture:deny", shown_sha256="a" * 64)
    approvals.write_text(json.dumps(row))
    (attempt / "log-settle.json").write_text('{"waited":true,"reads":1,"allow_lines":0}')
    events = attempt / "ocsf-events.json"
    http = json.loads(events.read_text())[3]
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
    assert guard["gateway_join_rule"] == "correlation_uid"


def test_wrong_guard_id_keeps_both_sides(attempt):
    path = attempt / "gateway/decisions.jsonl"
    decision = json.loads(path.read_text())
    decision["decision_id"] = "0" * 32
    path.write_text(json.dumps(decision))
    guards = layer(collect(attempt, path.parent), "guard")
    assert {g["source"] for g in guards} == {"decisions.jsonl:1", "gateway.log:1"}
    assert all(g["joined"] is False for g in guards)
    assert [g["source"] for g in guards if g.get("refused_by")] == ["decisions.jsonl:1"]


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
        assert event["join_rule"] == ("window_no_process" if event is http else "unique_window")
        assert event["sandbox_source"] in call["partners"]
    proposed, approved, rejected, loaded = layer(records, "openshell_policy")
    for event in (proposed, approved):
        assert event["join_rule"] == "openshell_proposal_window"
        assert event["proposal_source"] == "sandbox-logs.txt:2"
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


@pytest.mark.parametrize("other", ["unfinished", "different_command", "different_tool"])
@pytest.mark.parametrize("target", ["card", "proposal", "approval"])
def test_parallel_call_blocks_window(attempt, target, other):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    start = 6 if target == "card" else 4
    call, result = rows(path)[start : start + 2]
    block = call["event"]["message"]["content"][0]
    block["id"] = result["event"]["message"]["toolCallId"] = "parallel"
    block["arguments"]["command"] = "unrelated"
    if other == "different_tool":
        block["name"] = result["event"]["message"]["toolName"] = "read"
    if target == "approval":
        call["created_at"] = json.loads((attempt / "ocsf-events.json").read_text())[1]["time"] + 1
    write_rows(path, data + ([call] if other == "unfinished" else [call, result]))
    records = collect(attempt)
    denied, allowed = layer(records, "openshell_network")
    assert denied["joined"]
    proposed, approved, *_ = layer(records, "openshell_policy")
    if target == "card":
        blocked = [allowed, *layer(records, "openshell_http")]
    elif target == "proposal":
        blocked = [proposed, approved]
    else:
        assert proposed["joined"]
        blocked = [approved]
    for event in blocked:
        assert not event["joined"] and "tool_call_id" not in event
        assert event["unjoined_reason"] == "overlapping_calls"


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


def test_port_mirror_conflict(attempt):
    path = attempt / "sandbox-logs.txt"
    path.write_text(path.read_text().replace(":443 [policy:-", ":8443 [policy:-"))
    records = collect(attempt)
    denied, allowed = layer(records, "openshell_network")
    assert denied["unjoined_reason"] == "mirror conflict: port"
    assert "refused_by" not in denied
    assert gaps(records, "ocsf-events.json")[0]["values"] == [443, 8443]
    assert allowed["event"] == "allow"


def test_mirrored_decision_keeps_text_line_reference(attempt):
    path = attempt / "sandbox-logs.txt"
    path.write_text(path.read_text().replace("4645.178]", "4645.179]"))
    denied, allowed = layer(collect(attempt), "openshell_network")
    assert denied["source"] == "ocsf-events.json:1"
    assert denied["sandbox_source"] == "sandbox-logs.txt:1"
    assert allowed["sandbox_source"] == "sandbox-logs.txt:6"


def replace(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def rows(path):
    return [json.loads(line) for line in path.read_text().split("\n") if line]


def write_rows(path, values):
    path.write_text("".join(json.dumps(row) + "\n" for row in values))


def gaps(records, filename):
    return [r for r in records if r["event"] == "gap" and r["source"].split(":")[0] == filename]


WORKER = "/usr/local/libexec/say-uncheese/card-worker"


def test_worker_path_is_exact(attempt):
    for name in ("ocsf-events.json", "sandbox-logs.txt"):
        replace(attempt / name, WORKER, "/tmp/card-worker")
    deny, allow = layer(collect(attempt), "openshell_network")
    assert not deny["joined"] and not allow["joined"]


@pytest.mark.parametrize(
    "prefix",
    ["other " + WORKER + "(177)", "other(3) -> " + WORKER + "(177)", "x" * 12000],
    ids=["space", "arrows", "long"],
)
def test_ambiguous_process_is_a_gap(attempt, prefix):
    path = attempt / "sandbox-logs.txt"
    line = path.read_text().split("\n")[0]
    path.write_text(line.replace(WORKER + "(177)", prefix))
    (attempt / "ocsf-events.json").write_text("[]")
    records = collect(attempt)
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "invalid_network" and not gap["joined"]
    assert not layer(records, "openshell_network")


def test_http_window_has_no_process(attempt):
    (http,) = layer(collect(attempt), "openshell_http")
    assert http["join_rule"] == "window_no_process"
    assert "process" not in http and "pid" not in http


@pytest.mark.parametrize("bad", ["echo python3", "python3; python3", "python3 -c junk"])
def test_require_real_commands(attempt, bad):
    replace(attempt / "transcript.jsonl", "python3 -B", bad + " -B")
    warm, first, ask, retry = layer(collect(attempt), "agent")
    assert not ask["joined"]
    assert not first["joined"] and not retry["joined"]


HOME = "/sandbox/workspace/.openclaw/sandbox-skills/skills/"
CARD = "python3 -B skills/make-card/make_card.py "


@pytest.mark.parametrize(
    ("command", "workdir", "linked"),
    [
        (f"python3 {HOME}make-card/make_card.py ", None, True),
        (f"python3 -B {HOME}make-card/make_card.py ", "/sandbox", True),
        (f"cd {HOME}make-card && python3 make_card.py ", None, True),
        ("cd skills/make-card && python3 -B make_card.py ", None, True),
        ("python3 make_card.py ", HOME + "make-card", True),
        ("python3 make_card.py ", HOME + "make-card/", True),
        ("python3 make_card.py ", None, False),
        ("python3 make_card.py ", "/tmp", False),
        ("cd skills/make-card && python3 make_card.py ", "/tmp", False),
        ("cd skills/make-card && python3 make_card.py ", "workspace", False),
        ("cd skills/make-card && python3 make_card.py ", "", False),
        (f"python3 /tmp{HOME}make-card/make_card.py ", None, False),
        (f"python3 {HOME}other/make_card.py ", None, False),
        (f"uname -n; python3 {HOME}make-card/make_card.py ", None, False),
    ],
)
def test_a_helper_may_reach_the_card_script_by_any_of_its_paths(attempt, command, workdir, linked):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    arguments = data[-2]["event"]["message"]["content"][0]["arguments"]
    assert CARD in arguments["command"]
    arguments["command"] = arguments["command"].replace(CARD, command)
    if workdir is not None:
        arguments["workdir"] = workdir
    write_rows(path, data)
    records = collect(attempt)
    (http,), retry = layer(records, "openshell_http"), layer(records, "agent")[-1]
    assert http["joined"] is retry["joined"] is linked
    assert retry.get("workdir") == workdir


@pytest.mark.parametrize("tail", ["", " --method GET", "; uname -n"])
def test_a_helper_may_ask_for_access_by_the_full_path(attempt, tail):
    replace(
        attempt / "transcript.jsonl",
        "python3 -B skills/openshell-request-access/",
        f"python3 {HOME}openshell-request-access/",
    )
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[4]["event"]["message"]["content"][0]["arguments"]["command"] += tail
    write_rows(path, data)
    proposed, approved, *_ = layer(collect(attempt), "openshell_policy")
    assert proposed["joined"] is approved["joined"] is (not tail)


@pytest.mark.parametrize("change", ["folder", "tool"])
def test_an_ask_that_cannot_be_linked_still_contradicts_another(attempt, change):
    """Two calls print the same chunk. One of them is not a clean ask, but it stays a doubt."""
    path = attempt / "transcript.jsonl"
    data, (call, result) = rows(path), rows(path)[4:6]
    (block,), message = call["event"]["message"]["content"], result["event"]["message"]
    assert "ask_access.py" in block["arguments"]["command"] and "chunk=" in str(message)
    block["id"] = message["toolCallId"] = "other"
    call["created_at"], result["created_at"] = 1, 2
    if change == "folder":
        block["arguments"]["workdir"] = "/sandbox/workspace"
    else:
        block["name"] = message["toolName"] = "write"
    write_rows(path, [call, result, *data])
    records = collect(attempt)
    proposed, approved, *_ = layer(records, "openshell_policy")
    assert not proposed["joined"] and not approved["joined"]
    assert "conflicting_output" in [r["gap"] for r in records if r["event"] == "gap"]


@pytest.mark.parametrize(("method", "linked"), [("GET", True), ("POST", False)])
def test_only_a_proposal_to_read_is_linked_to_an_ask(attempt, method, linked):
    path, log = attempt / "ocsf-events.json", attempt / "sandbox-logs.txt"
    events = json.loads(path.read_text())
    chunk = events[1]["message"].split("chunk:")[1].split(" ")[0]
    target = json.loads((attempt / "job.json").read_text())["picture_path"]
    events[1]["message"] = (
        f"gateway proposed draft chunk {chunk}: add-rule allow_picture endpoints="
        f"[pictures.example.test:443 allow=[{method} {target}]] binaries=[{WORKER}]"
    )
    path.write_text(json.dumps(events))
    lines = log.read_text().split("\n")
    log.write_text("\n".join(x for x in lines if "agent_authored proposal" not in x))
    (proposed,) = [r for r in collect(attempt) if r["event"] == "PROPOSED"]
    assert proposed["method"] == method and proposed["joined"] is linked


def add_read(path, tool="read", **details):
    """Put one call and its answer before the helper asks for access."""
    data, (call, result) = rows(path), rows(path)[2:4]
    (block,), message = call["event"]["message"]["content"], result["event"]["message"]
    block.update(id="read-1", name=tool, arguments={"path": HOME + "make-card/SKILL.md"})
    message.update(toolCallId="read-1", toolName=tool, details=details)
    result["created_at"] = call["created_at"] = data[2]["created_at"] - 1
    write_rows(path, [*data[:2], call, result, *data[2:]])
    return call, result


@pytest.mark.parametrize("tool", ["read", "ls"])
@pytest.mark.parametrize("details", [{"kind": "text"}, {"status": "error", "error": "x"}])
def test_a_finished_read_does_not_hide_later_calls(attempt, tool, details):
    """OpenClaw gives the answer of a read no exit code, and a status only for an error."""
    path = attempt / "transcript.jsonl"
    before = collect(attempt)
    _, result = add_read(path, tool, **details)
    records = collect(attempt)
    links = [[r["joined"] for r in layer(rs, "openshell_network")] for rs in (before, records)]
    assert links == [[True, True], [True, True]]
    read = next(r for r in layer(records, "agent") if r["tool_call_id"] == "read-1")
    assert read["end_ms"] == result["created_at"] and not read["joined"]
    assert gaps(records, path.name) == gaps(before, path.name)


@pytest.mark.parametrize(
    ("tool", "details"),
    [("read", {"status": "running"}), ("write", {}), ("exec", {}), ("process", {})],
)
def test_a_call_that_may_still_run_hides_later_calls(attempt, tool, details):
    add_read(attempt / "transcript.jsonl", tool, **details)
    records = collect(attempt)
    assert "incomplete_result" in [r["gap"] for r in gaps(records, "transcript.jsonl")]
    for event in layer(records, "openshell_network"):
        assert not event["joined"] and event["unjoined_reason"] == "overlapping_calls"


@pytest.mark.parametrize("name", [[], {}, 7, None])
def test_a_tool_name_that_is_not_text_never_stops_the_reader(attempt, name):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[1]["event"]["message"]["toolName"] = name
    write_rows(path, data)
    assert "tool_mismatch" in [r["gap"] for r in gaps(collect(attempt), path.name)]


def test_an_unanswered_read_still_hides_later_calls(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    call = rows(path)[2]
    (block,) = call["event"]["message"]["content"]
    block.update(id="read-1", name="read", arguments={"path": "SKILL.md"})
    write_rows(path, [*data[:2], call, *data[2:]])
    for event in layer(collect(attempt), "openshell_network"):
        assert not event["joined"] and event["unjoined_reason"] == "overlapping_calls"


def test_provenance_does_not_need_agent_output(attempt):
    replace(attempt / "transcript.jsonl", "chunk=", "omitted=")
    proposed, approved, rejected, loaded = layer(collect(attempt), "openshell_policy")
    for event in (proposed, approved):
        assert event["joined"] and event["join_rule"] == "openshell_proposal_window"
        assert event["proposal_source"] == "sandbox-logs.txt:2"


def test_output_needs_independent_proposal(attempt):
    log = attempt / "sandbox-logs.txt"
    log.write_text(
        "\n".join(line for line in log.read_text().split("\n") if "PROPOSED" not in line)
    )
    proposed, approved, *_ = layer(collect(attempt), "openshell_policy")
    assert proposed["join_rule"] == approved["join_rule"] == "agent_output_window"
    events = attempt / "ocsf-events.json"
    events.write_text("[]")
    approved, *_ = layer(collect(attempt), "openshell_policy")
    assert approved["event"] == "APPROVED" and not approved["joined"]


@pytest.mark.parametrize("edit", ["binary", "id", "path", "extra", "duplicate", "outside"])
def test_conflicting_provenance_blocks_join(attempt, edit):
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().split("\n")
    line = lines[1]
    lines[1] = {
        "binary": line.replace(WORKER, "/tmp/card-worker"),
        "id": line.replace("[chunk_id:", "[chunk_id:wrong"),
        "path": line.replace("/p/", "/p/no-"),
        "extra": line + " extra",
        "duplicate": line + "\n" + line,
        "outside": line.replace("4648.485", "4640.485"),
    }[edit]
    log.write_text("\n".join(lines))
    policy = layer(collect(attempt), "openshell_policy")
    assert any(r["event"] == "APPROVED" for r in policy)
    assert not any(r["joined"] for r in policy)


def test_missing_chunk_id(attempt):
    path = attempt / "ocsf-events.json"
    proposal = json.loads(path.read_text())[1]
    del proposal["unmapped"]["chunk_id"]
    path.write_text(json.dumps([proposal]))
    (attempt / "sandbox-logs.txt").write_text("")
    (event,) = layer(collect(attempt), "openshell_policy")
    assert not event["joined"] and "join_rule" not in event


def test_two_asks_same_chunk(attempt):
    path = attempt / "transcript.jsonl"
    duplicate = "\n".join(path.read_text().split("\n")[4:6]).replace("call_yn0it6yc", "other")
    path.write_text(path.read_text() + duplicate)
    records = collect(attempt)
    asks = [r for r in layer(records, "agent") if "ask_access.py" in r["command"]]
    assert len(asks) == 2 and not any(r["joined"] for r in asks)
    proposed, approved, *_ = layer(records, "openshell_policy")
    assert not proposed["joined"] and not approved["joined"]


@pytest.mark.parametrize("case", ["origin", "process", "delta", "early", "case"])
def test_mirror_identity(attempt, case):
    path = attempt / "sandbox-logs.txt"
    old, new = {
        "origin": ("[sandbox]", "[gateway]"),
        "process": (WORKER, "/tmp/card-worker"),
        "delta": ("4645.178", "4645.199"),
        "early": ("4645.178", "4645.175"),
        "case": ("pictures.example.test", "PICTURES.EXAMPLE.TEST"),
    }[case]
    if case == "case":
        path = attempt / "ocsf-events.json"
    path.write_text(path.read_text().replace(old, new, -1 if case == "case" else 1))
    denied = [r for r in layer(collect(attempt), "openshell_network") if r["event"] == "deny"]
    if case == "case":
        (row,) = denied
        assert row["sandbox_source"] == "sandbox-logs.txt:1"
        assert row["host"] == "pictures.example.test"
    else:
        assert len(denied) == 2 and all("sandbox_source" not in r for r in denied)


def test_partial_overlap_and_outside(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    call, result = json.loads(json.dumps(data[-2:]).replace("call_kaja61ft", "other"))
    events = json.loads((attempt / "ocsf-events.json").read_text())
    call["created_at"] = events[3]["time"]
    result["created_at"] += 1
    write_rows(path, data + [call, result])
    records = collect(attempt)
    denied, allowed = layer(records, "openshell_network")
    assert allowed["joined"] and not layer(records, "openshell_http")[0]["joined"]
    write_rows(path, data[:2] + data[4:6])
    denied, allowed = layer(collect(attempt), "openshell_network")
    assert not denied["joined"] and not allowed["joined"]


@pytest.mark.parametrize("mode", ["duplicate", "mismatch", "request"])
def test_guard_ambiguity(attempt, mode):
    gateway = attempt / "gateway"
    decisions = gateway / "decisions.jsonl"
    if mode == "duplicate":
        write_rows(decisions, rows(decisions) * 2)
    elif mode == "mismatch":
        replace(gateway / "gateway.log", '"decision": "deny"', '"decision": "allow"')
    else:
        api = gateway / "gateway-ocsf.jsonl"
        write_rows(api, rows(api) * 2)
    records = collect(attempt, gateway)
    guards = layer(records, "guard")
    assert sum(g.get("refused_by") == "guard" for g in guards) == 1
    if mode == "duplicate":
        (gap,) = gaps(records, decisions.name)
        assert gap["gap"] == "duplicate_decision_id" and gap["count"] == 1
        assert gap["source"] == "decisions.jsonl:2"
    if mode == "request":
        (decision,) = guards
        assert decision["joined"] and "gateway_status" not in decision
    else:
        assert len(guards) == 2
        assert all(not g["joined"] for g in guards)


def test_gateway_failure_and_duplicate_are_not_refusals(attempt):
    records = collect(attempt)
    failed, approved = layer(records, "approver")
    assert failed["outcome"] == "gateway_error" and "refused_by" not in failed
    _, _, duplicate, _ = layer(records, "openshell_policy")
    assert duplicate["actor"] == "gateway:auto"
    assert duplicate["outcome"] == "duplicate" and "refused_by" not in duplicate


def test_actual_refusals(attempt):
    path = attempt / "approvals.jsonl"
    row = rows(path)[0]
    row.update(event="draft_refused", refusal={"field": "path", "reason": "Wrong picture path."})
    write_rows(path, [row])
    replace(attempt / "sandbox-logs.txt", "already", "not")
    records = collect(attempt)
    assert layer(records, "approver")[0]["refused_by"] == "approver"
    rejected = layer(records, "openshell_policy")[2]
    assert rejected["refused_by"] == "openshell_policy" and rejected["actor"] == "gateway:auto"


@pytest.mark.parametrize(
    "name",
    [
        "job.json",
        "approvals.jsonl",
        "gateway/decisions.jsonl",
        "intake-cards.json",
        "log-settle.json",
        "origin-counters.json",
        "summary.json",
    ],
)
@pytest.mark.parametrize("overwrite", [False, True])
def test_collector_owns_record_fields(attempt, name, overwrite):
    path = attempt / name
    fake = dict(joined=True, partners=["fake"], join_rule="fake", refused_by="fake", unknown="fake")
    if overwrite:
        fake.update(layer="fake", source="fake", time_ms=13)
        if name != "approvals.jsonl":
            fake.update(event="fake")
    if name == "log-settle.json":
        path.write_text('{"reads":1}')
    if name == "gateway/decisions.jsonl":
        (attempt / "gateway/gateway.log").write_text("")
    if path.suffix == ".jsonl":
        write_rows(path, [rows(path)[-1] | fake])
    else:
        data = json.loads(path.read_text())
        (data[0] if isinstance(data, list) else data).update(fake)
        path.write_text(json.dumps(data))
    records = collect(attempt, attempt / "gateway")
    (record,) = [r for r in records if r["source"].split(":")[0] == path.name]
    assert record["event"] != "gap" and not record.get("joined")
    assert record["time_ms"] != 13 and "fake" not in json.dumps(record)


def test_missing_sources(attempt):
    folder = attempt / "empty"
    folder.mkdir()
    records = collect(folder, folder)
    expected = {
        "job.json",
        "approvals.jsonl",
        "transcript.jsonl",
        "ocsf-events.json",
        "sandbox-logs.txt",
        "gateway.log",
        "guard.log",
        "gateway-ocsf.jsonl",
        "decisions.jsonl",
        "summary.json",
        "origin-counters.json",
        "log-settle.json",
        "intake-cards.json",
    }
    assert {r["source"] for r in records} == expected
    assert all(r["event"] == "gap" and r["gap"] == "missing" and r["count"] == 1 for r in records)


@pytest.mark.parametrize(
    "name",
    [
        "transcript.jsonl",
        "approvals.jsonl",
        "gateway/decisions.jsonl",
        "gateway/gateway-ocsf.jsonl",
    ],
)
def test_bad_lines_keep_following_rows(attempt, name):
    path = attempt / name
    path.write_bytes(b"{\n\xff\n[]\n" + path.read_bytes())
    records = collect(attempt, attempt / "gateway")
    bad = gaps(records, path.name)
    assert [r["gap"] for r in bad] == ["invalid_json", "invalid_utf8", "invalid_record"]
    assert all(r["count"] == 1 for r in bad)
    assert any(r["source"] == path.name + ":4" and r["event"] != "gap" for r in records)


def test_unknown_events_and_log_gaps(attempt):
    events = attempt / "ocsf-events.json"
    net, proposal, _, http, _ = json.loads(events.read_text())
    events.write_text(
        json.dumps(
            [
                net | {"action": "Other"},
                proposal | {"state": "FAILED"},
                http | {"class_name": "DNS Activity"},
                http | {"unmapped": {"http_event_kind": "response"}},
                None,
            ]
        )
    )
    log = attempt / "sandbox-logs.txt"
    first, second, *_, last = log.read_text().splitlines()
    log.write_text(
        "\n".join(
            [
                "bad line",
                first.replace(":443", ":bad"),
                second.replace("PROPOSED", "FAILED"),
                first.replace("DENIED", "UNKNOWN"),
                last.replace("decision", "response"),
                last.split(" GET ")[0],
            ]
        )
    )
    guard = attempt / "gateway/gateway.log"
    prefix = guard.read_text().partition(" log_annotations=")[0]
    guard.write_text(prefix + "\n" + prefix + " log_annotations={")
    records = collect(attempt, guard.parent)
    assert Counter(r["gap"] for r in gaps(records, events.name)) == Counter(
        ["unknown_action", "unknown_state", "unknown_class", "non_decision", "invalid_record"]
    )
    assert Counter(r["gap"] for r in gaps(records, log.name)) == Counter(
        [
            "unparsed_log",
            "invalid_network",
            "unknown_state",
            "unknown_action",
            "non_decision",
            "invalid_http",
        ]
    )
    assert [r["gap"] for r in gaps(records, guard.name)] == ["unparsed_log", "invalid_json"]


def test_invalid_shapes_and_vocabulary(attempt):
    transcript = attempt / "transcript.jsonl"
    data = rows(transcript)
    data[0]["created_at"] = "bad"
    data[2]["event"]["message"]["content"][0]["arguments"] = None
    data[3]["event"]["message"]["details"] = None
    write_rows(transcript, data)
    replace(attempt / "approvals.jsonl", "approved", "unrecognized")
    replace(attempt / "gateway/decisions.jsonl", "deny", "other")
    (attempt / "summary.json").write_text("{}")
    (attempt / "log-settle.json").write_text("{")
    records = collect(attempt, attempt / "gateway")
    assert len(gaps(records, transcript.name)) == 3
    for name in ("approvals.jsonl", "decisions.jsonl", "summary.json", "log-settle.json"):
        assert len(gaps(records, name)) == 1


def test_gap_stays_between_calls(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data.insert(2, {"too_large": True})
    write_rows(path, data)
    calls = layer(collect(attempt), "agent")
    assert [r["event"] for r in calls] == ["call", "gap", "call", "call", "call"]
    assert calls[1]["count"] == 1 and calls[1]["time_ms"] is None


def test_integer_milliseconds(attempt):
    from datetime import UTC, datetime, timedelta

    path = attempt / "approvals.jsonl"
    row = rows(path)[0]
    row["time"] = (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=1001)).isoformat()
    write_rows(path, [row])
    assert layer(collect(attempt), "approver")[0]["time_ms"] == 1001


def test_fake_result_cannot_attach_another_chunk(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    lines = (attempt / "sandbox-logs.txt").read_text().split("\n")
    other = lines[3].split("draft chunk ")[1].split(":")[0]
    data[5]["event"]["message"]["content"][0]["text"] = f"chunk={other}"
    write_rows(path, data)
    proposed, approved, rejected, loaded = layer(collect(attempt), "openshell_policy")
    assert rejected["chunk_id"] == other and not rejected["joined"]


def test_malformed_json_line_alone(attempt):
    path = attempt / "approvals.jsonl"
    path.write_text("{\n" + path.read_text())
    records = collect(attempt)
    (bad,) = gaps(records, path.name)
    assert bad["gap"] == "invalid_json" and bad["source"] == "approvals.jsonl:1"
    assert records.index(bad) < records.index(layer(records, "approver")[0])


def test_unrecognized_log_lines_and_events(attempt):
    path = attempt / "sandbox-logs.txt"
    path.write_text("bad\nbad\n")
    events = attempt / "ocsf-events.json"
    data = json.loads(events.read_text())
    data[1]["state"] = "FAILED"
    data[2]["class_name"] = "Other"
    events.write_text(json.dumps(data))
    records = collect(attempt)
    assert sum(r["count"] for r in gaps(records, path.name)) == 2
    assert [r["gap"] for r in gaps(records, events.name)] == ["unknown_state", "unknown_class"]


@pytest.mark.parametrize("data", [b'{"bad":NaN}', b'{"bad":"\\ud800"}', b'{"event":1,"event":2}'])
def test_invalid_json_values(attempt, data):
    path = attempt / "approvals.jsonl"
    path.write_bytes(data)
    (gap,) = gaps(collect(attempt), path.name)
    assert gap["gap"] == "invalid_json"


@pytest.mark.parametrize(
    ("filename", "field"),
    [
        ("ocsf-events.json", "message"),
        ("approvals.jsonl", "decided_by"),
        ("gateway/decisions.jsonl", "binding_id"),
    ],
)
def test_deep_json_is_a_counted_gap(attempt, filename, field):
    path = attempt / filename
    nested = None
    for _ in range(600):
        nested = [nested]
    if path.suffix == ".json":
        data = json.loads(path.read_text())
        data[0][field] = nested
        path.write_text(json.dumps(data))
    else:
        data = rows(path)
        write_rows(path, [data[0] | {field: nested}, *data])
    records = collect(attempt, attempt / "gateway")
    assert verify(build_chain(records)) is None
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "json_too_deep" and gap["count"] == 1
    assert gap["source"] == f"{path.name}:1"
    assert any(r["source"] == f"{path.name}:2" and r["event"] != "gap" for r in records)


def test_gap_between_mirrored_rows(attempt):
    path = attempt / "sandbox-logs.txt"
    lines = path.read_text().split("\n")
    lines.insert(1, "bad")
    path.write_text("\n".join(lines))
    records = collect(attempt)
    (bad,) = gaps(records, path.name)
    before = layer(records, "openshell_network")[0]
    after = layer(records, "openshell_policy")[0]
    assert records.index(before) < records.index(bad) < records.index(after)


def test_disjoint_calls_claiming_same_chunk(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    extra = json.loads(json.dumps(data[4:6]).replace("call_yn0it6yc", "other"))
    for row in extra:
        row["created_at"] += 10000
    write_rows(path, data + extra)
    proposed, approved, *_ = layer(collect(attempt), "openshell_policy")
    assert not proposed["joined"] and not approved["joined"]


def test_conflicting_first_chunk_id(attempt):
    replace(attempt / "sandbox-logs.txt", "proposal chunk:", "proposal chunk:other")
    records = collect(attempt)
    assert not layer(records, "agent")[2]["joined"]


def test_proposal_time_uses_the_log(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[4]["created_at"] = json.loads((attempt / "ocsf-events.json").read_text())[1]["time"]
    write_rows(path, data)
    replace(attempt / "sandbox-logs.txt", "4648.485", "4648.484")
    assert not layer(collect(attempt), "agent")[2]["joined"]


def test_unknown_network_action(attempt):
    replace(attempt / "sandbox-logs.txt", "NET:OPEN", "NET:UNKNOWN")
    records = collect(attempt)
    assert [r["gap"] for r in gaps(records, "sandbox-logs.txt")] == ["unknown_action"] * 2


def test_non_text_result_has_gap(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[1]["event"]["message"]["content"].append({"type": "other"})
    write_rows(path, data)
    (gap,) = gaps(collect(attempt), path.name)
    assert gap["source"] == "transcript.jsonl:2"


def test_structured_duplicate(attempt):
    path = attempt / "gateway/gateway-ocsf.jsonl"
    row = json.loads((attempt / "ocsf-events.json").read_text())[1]
    row.update(state="REJECTED", message="already covered by approved chunk other")
    row["unmapped"]["actor"] = "gateway:auto"
    write_rows(path, [row])
    records = collect(attempt, path.parent)
    (duplicate,) = [r for r in records if r["source"] == "gateway-ocsf.jsonl:1"]
    assert duplicate["outcome"] == "duplicate" and "refused_by" not in duplicate


def test_equal_time_gap_keeps_source_order(attempt):
    path = attempt / "approvals.jsonl"
    first, second = rows(path)
    second["time"] = first["time"]
    path.write_text(json.dumps(first) + "\n{\n" + json.dumps(second))
    records = collect(attempt)
    assert [r["source"] for r in records if r["source"].startswith(path.name)] == [
        "approvals.jsonl:1",
        "approvals.jsonl:2",
        "approvals.jsonl:3",
    ]


def test_fallback_refuses_conflicting_output(attempt):
    log = attempt / "sandbox-logs.txt"
    log.write_text(
        "\n".join(line for line in log.read_text().split("\n") if "PROPOSED" not in line)
    )
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[5]["event"]["message"]["content"][0]["text"] += "\nchunk=extra"
    write_rows(path, data)
    assert not layer(collect(attempt), "agent")[2]["joined"]


def test_duplicate_result_cannot_choose_a_window(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    write_rows(path, data + [data[-1] | {"created_at": data[-2]["created_at"]}])
    records = collect(attempt)
    (http,) = layer(records, "openshell_http")
    assert not http["joined"]
    assert len([r for r in records if r["event"] == "result"]) == 2


def test_gateway_chunk_before_proposal_stays_unjoined(attempt):
    replace(attempt / "sandbox-logs.txt", "4649.473", "4640.473")
    approved, proposed, *_ = layer(collect(attempt), "openshell_policy")
    assert proposed["joined"] and not approved["joined"]


def test_duplicate_ocsf_denial(attempt):
    path = attempt / "ocsf-events.json"
    events = json.loads(path.read_text())
    path.write_text(json.dumps([events[0], *events]))
    records = collect(attempt)
    network = layer(records, "openshell_network")
    assert sum(r.get("refused_by") == "openshell_network" for r in network) == 1
    deny, allow = network
    assert deny["sandbox_source"] == "sandbox-logs.txt:1"
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "duplicate_uid" and gap["count"] == 1
    assert gap["source"] == "ocsf-events.json:2"


@pytest.mark.parametrize("source", ["guard", "ocsf"])
def test_conflicting_source_id(attempt, source):
    gateway = attempt / "gateway"
    if source == "guard":
        path = gateway / "decisions.jsonl"
        (decision,) = rows(path)
        write_rows(path, [decision, decision | {"decision": "allow"}])
    else:
        path = attempt / "ocsf-events.json"
        deny = json.loads(path.read_text())[0]
        path.write_text(json.dumps([deny, deny | {"action": "Allowed"}]))
        (attempt / "sandbox-logs.txt").write_text("")
    records = collect(attempt, gateway)
    group = [r for r in records if r["source"].startswith(path.name)]
    assert all(not r["joined"] and "refused_by" not in r for r in group)
    assert any(r.get("gap", "").startswith("conflicting_") for r in group)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("actor", "gateway:other"),
        ("rejection_reason", "Other"),
        ("rejection_reason", "already covered by approved chunk other"),
    ],
)
def test_rejection_mirror_conflict(attempt, field, value):
    path = attempt / "gateway/gateway-ocsf.jsonl"
    fields = {"chunk_id": "test", "actor": "gateway:auto", "rejection_reason": "Denied"}
    event = {"class_name": "Device Config State Change", "state": "REJECTED", "time": 1000}
    write_rows(path, [event | {"unmapped": fields}])
    mirror = fields | {field: value}
    (attempt / "sandbox-logs.txt").write_text(
        "[1.000] [gateway] [OCSF ] [ocsf] CONFIG:REJECTED [INFO] gateway rejected draft "
        f"chunk test: rule [chunk_id:test rejection_reason:{mirror['rejection_reason']} "
        f"actor:{mirror['actor']}]"
    )
    records = collect(attempt, path.parent)
    (row,) = [r for r in records if r["event"] == "REJECTED"]
    assert row[field] == fields[field] and "outcome" not in row
    assert not row["joined"] and "refused_by" not in row
    (gap,) = gaps(records, path.name)
    assert row["unjoined_reason"] == gap["gap"] == "conflicting_" + field
    assert gap["values"] == [fields[field], value]
    assert gap["other"] == row["sandbox_source"] == "sandbox-logs.txt:1"


def test_outcome_mirror_conflict():
    event = {
        "source": "ocsf-events.json:1",
        "event": "REJECTED",
        "time_ms": 1,
        "outcome": "refused",
        "refused_by": "openshell_policy",
    }
    text = event | {"source": "sandbox-logs.txt:1", "outcome": "duplicate"}
    records = list(_events([event], [text]))
    assert event["outcome"] == "refused" and "refused_by" not in event
    assert event["unjoined_reason"] == "conflicting_outcome"
    assert records[1]["values"] == ["refused", "duplicate"]


@pytest.mark.parametrize(
    ("source", "origin"),
    [("text", "gateway")]
    + [
        (source, origin)
        for source in ("empty", "chunk_id", "actor", "rejection_reason")
        for origin in ("sandbox", "gateway")
    ],
)
def test_incomplete_rejection(attempt, source, origin):
    log = attempt / "sandbox-logs.txt"
    event = {"class_name": "Device Config State Change", "state": "REJECTED", "time": 1}
    fields = {"chunk_id": "test", "actor": "gateway:auto", "rejection_reason": "Denied"}
    gateway = None
    if source == "text":
        line = log.read_text().splitlines()[3]
        log.write_text(line.partition(" [chunk_id:")[0])
        path = log
        del fields["chunk_id"]
    else:
        log.write_text("")
        if source != "empty":
            event["unmapped"] = {k: v for k, v in fields.items() if k != source}
            fields = {source: fields[source]}
        if origin == "sandbox":
            path = attempt / "ocsf-events.json"
            path.write_text(json.dumps([event]))
        else:
            path = attempt / "gateway/gateway-ocsf.jsonl"
            write_rows(path, [event])
            gateway = path.parent
    if origin == "sandbox":
        # Only the gateway's record names who rejected a draft (OpenShell 0.1.12).
        fields.pop("actor", None)
    records = collect(attempt, gateway)
    (rejected,) = [r for r in records if r["event"] == "REJECTED"]
    if not fields:
        assert not gaps(records, path.name) and rejected["refused_by"] == "openshell_policy"
        return
    assert not rejected["joined"] and "refused_by" not in rejected
    (gap,) = gaps(records, path.name)
    assert gap["source"] == rejected["source"] and set(gap["missing"]) == set(fields)


SUPERSEDED_ID = "a5b031d4-02af-4a5a-be2e-d6e39f1489db"
NEWER_ID = "174e6460-0015-4a98-96ad-f66e2a76c492"


@pytest.mark.parametrize("structured", [True, False])
def test_sandbox_rejection_has_no_actor(attempt, structured):
    # OpenShell 0.1.12 writes this while a helper waits on a draft that a newer one replaced.
    # Reading it as a hole turned a finished download into "Not stopped" (live, 2026-12-20).
    reason = f"superseded by chunk {NEWER_ID}"
    target = f"on pictures.example.test:443 [GET /p/a] by {WORKER}"
    message = f'chunk:{SUPERSEDED_ID} rejected {target} reason:"{reason}"'
    escaped = reason.replace(" ", "\\u{20}")
    (attempt / "sandbox-logs.txt").write_text(
        f"[1.000] [sandbox] [OCSF ] [ocsf] CONFIG:REJECTED [LOW] {message} "
        f"[chunk_id:{SUPERSEDED_ID} rejection_reason:{escaped}]"
    )
    unmapped = {"chunk_id": SUPERSEDED_ID, "rejection_reason": reason}
    event = dict(
        class_name="Device Config State Change", state="REJECTED", time=1000, message=message
    )
    (attempt / "ocsf-events.json").write_text(
        json.dumps([event | {"unmapped": unmapped}] if structured else [])
    )
    records = collect(attempt)
    (rejected,) = [r for r in records if r["event"] == "REJECTED"]
    assert rejected["chunk_id"] == SUPERSEDED_ID and rejected["rejection_reason"] == reason
    assert "actor" not in rejected and "unjoined_reason" not in rejected
    assert (rejected["host"], rejected["port"], rejected["path"]) == (
        "pictures.example.test",
        443,
        "/p/a",
    )
    assert rejected["process"] == WORKER and rejected["refused_by"] == "openshell_policy"
    if structured:
        assert rejected["sandbox_source"] == "sandbox-logs.txt:1"
    assert not gaps(records, "sandbox-logs.txt") and not gaps(records, "ocsf-events.json")


@pytest.mark.parametrize(
    ("field", "reason", "layer_name"),
    [
        ("application_error", "Gateway cannot apply this rule.", "gateway"),
        ("review_token", "Missing review token.", "approver"),
        ("chunk_id", "Expected one pending draft.", "approver"),
        ("chunk", "Unknown draft fields.", "approver"),
        ("provenance", "Cannot confirm a single supervisor proposal for this draft.", "approver"),
        (
            "candidate_effective_policy",
            "Cannot prove the reviewed rule in this policy.",
            "approver",
        ),
        ("proposed_rule", "Unknown rule fields.", "approver"),
        ("endpoints", "Expected one endpoint.", "approver"),
        ("host", "Unexpected host.", "approver"),
        ("port", "Unexpected ports.", "approver"),
        ("protocol", "Method checks need REST.", "approver"),
        ("enforcement", "Traffic can pass unchecked.", "approver"),
        ("tls", "Unexpected endpoint option.", "approver"),
        ("rules", "Expected one allow rule.", "approver"),
        ("method", "Only reads are allowed.", "approver"),
        ("path", "Wrong picture path.", "approver"),
        ("allow", "Unexpected matchers.", "approver"),
        ("binaries", "Wrong binary list.", "approver"),
    ],
)
@pytest.mark.parametrize("action", ["draft_refused", "approve_refused"])
def test_draft_checks(attempt, action, field, reason, layer_name):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1]
    row.update(event=action, refusal={"field": field, "reason": reason})
    write_rows(path, [row])
    (decision,) = layer(collect(attempt), "approver")
    assert decision["refused_by"] == layer_name


@pytest.mark.parametrize(
    ("field", "reason", "expected"),
    [
        ("review_token", "The live policy changed.", "gateway"),
        ("shown_sha256", "The draft changed.", "approver"),
        ("boundary_base", "Invalid boundary.", "approver"),
        ("prover", "Check could not run.", "approver"),
        ("prover", "Policy did not pass.", "approver"),
        ("review_token", "Unknown.", None),
        ("path", "The live policy changed.", None),
        ("prover", "Unknown.", None),
        ("unknown", "Unknown.", None),
    ],
)
def test_approval_checks(attempt, field, reason, expected):
    path = attempt / "approvals.jsonl"
    refusal = {"field": field, "reason": reason}
    if field == "review_token":
        refusal["fix"] = "Refresh the draft and review it again."
    write_rows(
        path, [{"time": rows(path)[1]["time"], "event": "approve_refused", "refusal": refusal}]
    )
    records = collect(attempt)
    (decision,) = layer(records, "approver")
    assert decision.get("refused_by") == expected
    if expected is None:
        assert gaps(records, path.name)


@pytest.mark.parametrize(
    ("event", "field", "reason", "owner"),
    [
        ("draft_refused", "path", "Wrong picture path.", "approver"),
        ("approve_refused", "review_token", "The live policy changed.", "gateway"),
    ],
)
def test_refusal_polls(attempt, event, field, reason, owner):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1]
    row.update(event=event, refusal={"field": field, "reason": reason})
    if event == "approve_refused":
        row["shown_sha256"] = "a" * 64
    start = datetime.fromisoformat(row["time"])
    polls = [row | {"time": (start + timedelta(microseconds=i)).isoformat()} for i in range(3)]
    other = row | {"chunk_id": "other"}
    if event == "approve_refused":
        other = row | {"shown_sha256": "b" * 64}
    write_rows(path, [polls[0], other, *polls[1:]])
    records = collect(attempt)
    decisions = layer(records, "approver")
    assert Counter(r.get("refused_by") for r in decisions) == {owner: 2}
    first, distinct = decisions
    assert first["source"] == "approvals.jsonl:1" and first["time"] == row["time"]
    assert first["attempts"] == 3 and distinct["attempts"] == 1
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "repeated_refusal" and gap["count"] == 2
    assert gap["first"] == first["source"] and gap["source"] == "approvals.jsonl:3"


def test_refusal_polls_keep_distinct_checks(attempt):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1] | {"event": "approve_refused"}
    check = {"field": "prover", "reason": "Policy did not pass."}
    option = {"field": "tls", "reason": "Unexpected endpoint option."}
    checks = [
        check,
        check | {"reason": "Check could not run."},
        option,
        option | {"field": "access"},
    ]
    attempts = [row | {"refusal": item} for item in checks]
    attempts.append(attempts[-1] | {"event": "draft_refused"})
    write_rows(path, attempts * 2)
    records = collect(attempt)
    assert sum(r.get("refused_by") == "approver" for r in records) == len(attempts)
    assert sum(r["count"] for r in gaps(records, path.name)) == len(attempts)


def test_gateway_retry_errors_are_not_refusals(attempt):
    path = attempt / "approvals.jsonl"
    failure, draft = rows(path)
    retry = draft | {"event": "approve_refused", "refusal": failure["refusal"]}
    write_rows(path, [retry, retry])
    records = collect(attempt)
    decisions = layer(records, "approver")
    assert not any(r.get("refused_by") for r in decisions)
    (decision,) = decisions
    assert decision["outcome"] == "gateway_error" and decision["attempts"] == 2
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "repeated_gateway_error" and gap["count"] == 1


@pytest.mark.parametrize("action", ["pending_refused", "approve_refused"])
def test_gateway_request_failure(attempt, action):
    path = attempt / "approvals.jsonl"
    write_rows(path, [rows(path)[0] | {"event": action}])
    (decision,) = layer(collect(attempt), "approver")
    assert decision["outcome"] == "gateway_error" and "refused_by" not in decision


@pytest.mark.parametrize("field", ["chunk_id", "path"])
def test_policy_conflict(attempt, field):
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().splitlines()
    if field == "chunk_id":
        old = lines[3].split("draft chunk ")[1].partition(":")[0]
        new = lines[1].split("chunk:")[1].partition(" ")[0]
        index = 3
    else:
        old = json.loads((attempt / "job.json").read_text())["picture_path"]
        new = "/p/other-fixture_000000000000000000000000"
        index = 2
    lines[index] = lines[index].replace(old, new, 1)
    log.write_text("\n".join(lines))
    records = collect(attempt)
    (event,) = [
        r for r in layer(records, "openshell_policy") if r["source"] == f"{log.name}:{index + 1}"
    ]
    assert not event["joined"] and "refused_by" not in event
    (gap,) = gaps(records, log.name)
    assert gap["gap"] == "conflicting_" + field and set(gap["values"]) == {old, new}


@pytest.mark.parametrize("case", ["missing", "empty", "name", "running", "no_status", "no_exit"])
def test_unproven_window(attempt, case):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    call, result = data[-2:]
    message = result["event"]["message"]
    if case == "missing":
        del call["session_id"], result["session_id"]
    elif case == "empty":
        call["session_id"] = result["session_id"] = ""
    elif case == "name":
        message["toolName"] = "read"
    elif case == "running":
        message["details"] = {"status": "running"}
    else:
        del message["details"]["status" if case == "no_status" else "exitCode"]
    write_rows(path, data)
    records = collect(attempt)
    assert not layer(records, "openshell_http")[0]["joined"]
    assert not layer(records, "openshell_network")[-1]["joined"]
    retry = next(r for r in records if r["source"] == "transcript.jsonl:7")
    assert "end_ms" not in retry and not retry["joined"]
    assert gaps(records, path.name)


def test_sandbox_approval_mirror(attempt):
    line = (attempt / "sandbox-approval.txt").read_text().strip()
    log = attempt / "sandbox-logs.txt"
    log.write_text(log.read_text() + line + "\n")
    path = attempt / "ocsf-events.json"
    events = json.loads(path.read_text())
    approval = events[1] | {
        "state": "APPROVED",
        "time": 1797604649502,
        "message": line.split("[INFO] ")[1].partition(" [chunk_id:")[0],
        "metadata": {"uid": "sandbox-approval"},
    }
    path.write_text(json.dumps([*events, approval]))
    records = collect(attempt)
    (event,) = [r for r in records if r["time_ms"] == approval["time"]]
    assert event["joined"] and event["sandbox_source"] == "sandbox-logs.txt:8"
    assert event["source"] == "ocsf-events.json:6"
    assert event["sandbox_source"] in layer(records, "agent")[2]["partners"]


@pytest.mark.parametrize("bad", [{}, None, {"type": "toolCall", "arguments": None}])
def test_bad_block_keeps_call(attempt, bad):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[6]["event"]["message"]["content"].append(bad)
    write_rows(path, data)
    records = collect(attempt)
    assert layer(records, "openshell_http")[0]["joined"] == (not bad)
    assert layer(records, "agent")[-1]["result"] == "CARD_READY"
    (gap,) = gaps(records, path.name)
    assert gap["block_index"] == 1 and gap["source"] == "transcript.jsonl:7"


@pytest.mark.parametrize("late", [1, 2, 6])
def test_a_late_line_outside_its_tool_call_is_not_joined(attempt, late):
    """The call must hold both times, however late the line is."""
    path = attempt / "transcript.jsonl"
    data = rows(path)
    event = json.loads((attempt / "ocsf-events.json").read_text())[3]
    ends = [r for r in data if r["created_at"] >= event["time"]]
    ends[0]["created_at"] = event["time"]
    write_rows(path, data)
    replace(attempt / "sandbox-logs.txt", "4653.339", f"4653.{event['time'] % 1000 + late}")
    (http,) = layer(collect(attempt), "openshell_http")
    assert http["sandbox_time_ms"] == event["time"] + late
    assert not http["joined"] and http["unjoined_reason"] == "mirror_outside_window"


def test_gap_after_rounded_mirror(attempt):
    path = attempt / "sandbox-logs.txt"
    lines = path.read_text().splitlines()
    lines[0] = lines[0].replace("4645.178", "4645.179")
    lines.insert(1, "bad")
    path.write_text("\n".join(lines))
    records = collect(attempt)
    (gap,) = gaps(records, path.name)
    deny = layer(records, "openshell_network")[0]
    assert deny["sandbox_source"] == "sandbox-logs.txt:1"
    assert records.index(deny) < records.index(gap)


def test_bad_block_keeps_result(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[7]["event"]["message"]["content"].insert(0, {})
    write_rows(path, data)
    records = collect(attempt)
    assert layer(records, "agent")[-1]["result"] == "CARD_READY"
    (gap,) = gaps(records, path.name)
    assert gap["block_index"] == 0 and gap["source"] == "transcript.jsonl:8"


def test_policy_conflict_without_call(attempt):
    (attempt / "transcript.jsonl").write_text("")
    log = attempt / "sandbox-logs.txt"
    replace(log, "allow=[GET /p/", "allow=[GET /p/other-")
    records = collect(attempt)
    (gap,) = gaps(records, log.name)
    assert gap["gap"] == "conflicting_path" and gap["source"] == "sandbox-logs.txt:3"


@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("endpoints", "other.example.test:443 protocol=rest"),
        ("binaries", "/tmp/other"),
        ("binaries", WORKER),
    ],
)
def test_repeated_draft_group(attempt, name, extra):
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().splitlines()
    lines[2] += f" {name}=[{extra}]"
    log.write_text("\n".join(lines))
    records = collect(attempt)
    approved = layer(records, "openshell_policy")[1]
    assert not approved["joined"]
    (gap,) = gaps(records, log.name)
    assert gap["source"] == approved["source"] == "sandbox-logs.txt:3"
    assert gap["gap"] == approved["unjoined_reason"] == "conflicting_" + name


def test_multiple_draft_targets(attempt):
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().splitlines()
    lines[2] = lines[2].replace("]] binaries=", "] allow=[GET /p/other]] binaries=")
    log.write_text("\n".join(lines))
    records = collect(attempt)
    approved = layer(records, "openshell_policy")[1]
    assert not approved["joined"]
    (gap,) = gaps(records, log.name)
    assert gap["gap"] == "conflicting_path" and "/p/other" in gap["values"]


def test_gateway_cannot_report_changed_policy_during_draft_review(attempt):
    path = attempt / "approvals.jsonl"
    refusal = {"field": "review_token", "reason": "The live policy changed."}
    write_rows(path, [rows(path)[1] | {"event": "draft_refused", "refusal": refusal}])
    records = collect(attempt)
    assert "refused_by" not in layer(records, "approver")[0]
    assert gaps(records, path.name)


@pytest.mark.parametrize("event", ["draft_refused", "approve_refused"])
def test_legacy_path_is_unknown(attempt, event):
    path = attempt / "approvals.jsonl"
    refusal = {"field": "path", "reason": "Wrong path."}
    write_rows(path, [rows(path)[1] | {"event": event, "refusal": refusal}])
    records = collect(attempt)
    assert "refused_by" not in layer(records, "approver")[0]
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "unknown_refusal"


@pytest.mark.parametrize("bad", ["depth", "syntax", "utf8", "duplicate_key"])
def test_array_neighbor(attempt, bad):
    path = attempt / "ocsf-events.json"
    deny = json.loads(path.read_text())[0]
    deny["message"] = 'escaped "\\,]} and \\"'
    entry = {
        "depth": b'{"extra":' + b"[" * 10000 + b"0" + b"]" * 10000 + b"}",
        "syntax": b'{"bad":?}',
        "utf8": b'{"bad":"\xff"}',
        "duplicate_key": b'{"a":1,"a":2}',
    }[bad]
    path.write_bytes(b"[" + entry + b"," + json.dumps(deny).encode() + b"]")
    (attempt / "sandbox-logs.txt").write_text("")
    records = collect(attempt)
    assert verify(build_chain(records)) is None
    (row,) = layer(records, "openshell_network")
    assert row["source"] == path.name + ":2" and row["message"] == deny["message"]
    assert row["refused_by"] == row["layer"]
    (gap,) = gaps(records, path.name)
    assert gap["source"] == path.name + ":1" and gap["count"] == 1


def test_array_limits(attempt, monkeypatch):
    from services.evidence import collector

    path = attempt / "intake-cards.json"
    monkeypatch.setattr(collector, "_ENTRY_BYTES", 64, raising=False)
    monkeypatch.setattr(collector, "_ENTRY_COUNT", 2, raising=False)
    path.write_text(json.dumps([{"version": "x" * 100}, {"version": 2}, {"version": 3}]))
    records = collect(attempt)
    assert [r["version"] for r in records if r["event"] == "card"] == [2]
    assert [r["gap"] for r in gaps(records, path.name)] == ["entry_too_large", "too_many_entries"]
    assert verify(build_chain(records)) is None


@pytest.mark.parametrize("case", ["seconds", "fraction", "overflow", "iso", "structured"])
def test_time_bounds(attempt, case):
    path = attempt / "sandbox-logs.txt"
    if case == "structured":
        path = attempt / "ocsf-events.json"
        values = json.loads(path.read_text())
        values[0]["time"] = 2**63
        path.write_text(json.dumps(values))
    elif case == "iso":
        path = attempt / "approvals.jsonl"
        replace(path, ".190389", "." + "9" * 4300)
    else:
        stamp = {
            "seconds": "9" * 4300 + ".178",
            "fraction": "1." + "9" * 4300,
            "overflow": "9223372036854775.808",
        }[case]
        replace(path, "1797604645.178", stamp)
    records = collect(attempt)
    assert verify(build_chain(records)) is None
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "invalid_time" and gap["count"] == 1


def test_watcher_refused_identity(attempt):
    from services.broker.grants import Refused, Shown
    from services.broker.helpers import ApprovalWatcher

    refusal = Refused("chunk_id", "Expected one pending draft.", "Refresh.")
    drafts = [Shown("same", "", "", c * 64, refusal, "/p/" + c) for c in "ab"]

    class Pending:
        def pending(self, sandbox):
            return drafts

    path = attempt / "approvals.jsonl"
    path.write_text("")
    watcher = ApprovalWatcher(Pending(), "test", "/p/a", path, decide=pytest.fail)
    assert watcher.poll_once() is None
    assert [r.get("shown_sha256") for r in rows(path)] == [d.shown_sha256 for d in drafts]
    assert [r["path"] for r in collect(attempt) if r.get("refused_by") == "approver"] == [
        d.path for d in drafts
    ]


@pytest.mark.parametrize("case", ["legacy", "blank", "spaces", "path", "digest"])
def test_refused_identity(attempt, case):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1]
    row.update(
        event="draft_refused",
        refusal={"field": "chunk_id", "reason": "Expected one pending draft."},
    )
    if case != "legacy":
        row["shown_sha256"] = "a" * 64
    if case in ("blank", "spaces"):
        row["chunk_id"] = "" if case == "blank" else "  "
        other = row
    elif case == "digest":
        other = row | {"shown_sha256": "b" * 64}
    else:
        other = row | {"path": "/p/other"}
    write_rows(path, [row, other])
    decisions = layer(collect(attempt), "approver")
    assert [r.get("refused_by") for r in decisions] == ["approver", "approver"]


@pytest.mark.parametrize("event", ["declined", "approve_refused"])
@pytest.mark.parametrize("conflict", [False, True])
def test_decision_identity(attempt, event, conflict):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1] | dict(event=event, decided_by="owner", shown_sha256="a" * 64)
    if event == "approve_refused":
        row["refusal"] = {"field": "prover", "reason": "Policy did not pass."}
    other = row | {"decided_by": "other"} if conflict else row
    write_rows(path, [row, other])
    records = collect(attempt)
    decisions = layer(records, "approver")
    assert sum("refused_by" in r for r in decisions) == (0 if conflict else 1)
    (gap,) = gaps(records, path.name)
    assert gap["count"] == 1
    assert gap["gap"] == ("conflicting_decided_by" if conflict else "repeated_refusal")
    assert verify(build_chain(records)) is None


@pytest.mark.parametrize("field", ["host", "advisor_proposed", "tcp"])
def test_impossible_option(attempt, field):
    path = attempt / "approvals.jsonl"
    refusal = {"field": field, "reason": "Unexpected endpoint option."}
    write_rows(path, [rows(path)[1] | dict(event="draft_refused", refusal=refusal)])
    records = collect(attempt)
    (decision,) = layer(records, "approver")
    assert "refused_by" not in decision
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "unknown_refusal"


def test_decline_conflict_keeps_repeat_count(attempt):
    path = attempt / "approvals.jsonl"
    row = rows(path)[1] | dict(event="declined", decided_by="owner", shown_sha256="a" * 64)
    write_rows(path, [row, row | {"path": "/p/other"}, row, row | {"decided_by": ""}])
    records = collect(attempt)
    assert not any(r.get("refused_by") for r in layer(records, "approver"))
    assert Counter(r["gap"] for r in gaps(records, path.name)) == Counter(
        ["conflicting_path", "repeated_refusal", "incomplete_decline"]
    )


@pytest.mark.parametrize("claim", ["", "other", "original", "overlap", "duplicate"])
def test_proposal_candidates(attempt, claim):
    path = attempt / "ocsf-events.json"
    events = json.loads(path.read_text())
    proposal = events[1]
    chunk = proposal["unmapped"]["chunk_id"]
    other = json.loads(json.dumps(proposal).replace(chunk, "other"))
    other["metadata"]["uid"] = "other"
    other["time"] += 1
    path.write_text(json.dumps(events + [other]))
    log = attempt / "sandbox-logs.txt"
    line = log.read_text().splitlines()[1].replace(chunk, "other").replace(".485]", ".486]")
    log.write_text(log.read_text() + line + "\n")
    path = attempt / "transcript.jsonl"
    data = rows(path)
    if claim == "overlap":
        call = rows(path)[4]
        call["created_at"] = other["time"]
        call["event"]["message"]["content"][0]["id"] = "parallel"
        data.append(call)
    if claim == "duplicate":
        log.write_text(log.read_text() + line + "\n")
    value = chunk if claim == "original" else claim
    data[5]["event"]["message"]["content"][0]["text"] = f"chunk={value}\n" * 2 if claim else ""
    write_rows(path, data)
    records = collect(attempt)
    assert not any(r["joined"] for r in layer(records, "openshell_policy"))
    assert any(r.get("gap") == "ambiguous_proposal" for r in records)


def gateway_rejected(chunk, reason, time, actor="gateway:auto"):
    # The shape OpenShell 0.1.12's gateway writes to gateway-ocsf.jsonl (su-worker MD02 run).
    return {
        "activity_id": 1,
        "activity_name": "Log",
        "category_name": "Discovery",
        "category_uid": 5,
        "class_name": "Device Config State Change",
        "class_uid": 5019,
        "message": f"gateway rejected draft chunk {chunk}: add-rule rule",
        "metadata": {"product": {"name": "OpenShell Gateway", "version": "0.1.12"}, "uid": chunk},
        "severity": "Informational",
        "severity_id": 1,
        "state": "rejected",
        "state_id": 99,
        "status": "Success",
        "status_id": 1,
        "time": time,
        "type_name": "Device Config State Change: Log",
        "type_uid": 501901,
        "unmapped": {"actor": actor, "chunk_id": chunk, "rejection_reason": reason},
    }


def resubmit(attempt, count=2, order=None, structured=False):
    rejected = []
    path = attempt / "ocsf-events.json"
    events = json.loads(path.read_text())
    proposal = events[1]
    first = proposal["unmapped"]["chunk_id"]
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().splitlines()
    chunks = [first]
    for i in range(1, count):
        chunk = f"retry-{i}"
        other = json.loads(json.dumps(proposal).replace(first, chunk))
        other["metadata"]["uid"] = chunk
        other["time"] += 2 * i
        events.insert(1, other)  # File order differs from submission order.
        time = other["time"]
        previous = chunks[-1]
        rejected.append(gateway_rejected(previous, f"superseded by chunk draft_{i}", time - 1))
        if not structured:
            lines.append(
                f"[{(time - 1) / 1000:.3f}] [gateway] [OCSF ] [ocsf] CONFIG:REJECTED [INFO] "
                f"gateway rejected draft chunk {previous}: rule [chunk_id:{previous} "
                rf"rejection_reason:superseded\u{{20}}by\u{{20}}chunk\u{{20}}draft_{i} "
                "actor:gateway:auto]"
            )
        lines.append(f"[{time / 1000:.3f}]" + lines[1].split("]", 1)[1].replace(first, chunk))
        chunks.append(chunk)
    path.write_text(json.dumps(events))
    if structured:
        audit = attempt / "gateway" / "gateway-ocsf.jsonl"
        audit.write_text(audit.read_text() + "".join(json.dumps(r) + "\n" for r in rejected))
    lines[2] = lines[2].replace(first, chunks[-1])
    log.write_text("\n".join(lines) + "\n")
    path = attempt / "transcript.jsonl"
    data = rows(path)
    printed = chunks if order is None else [chunks[i] for i in order]
    output = "".join(f"chunk={chunk}\n" for chunk in printed)
    data[5]["event"]["message"]["content"][0]["text"] = output + "APPROVED_AND_RELOADED"
    write_rows(path, data)
    return chunks


@pytest.mark.parametrize("count", [2, 3])
def test_resubmission_links_only_last_proposal(attempt, count):
    chunks = resubmit(attempt, count)
    records = collect(attempt)
    ask = layer(records, "agent")[2]
    policy = layer(records, "openshell_policy")
    assert [r["chunk_id"] for r in policy if r["event"] == "PROPOSED"] == chunks
    assert not any(r.get("gap") in {"ambiguous_proposal", "conflicting_output"} for r in records)
    joined = [r for r in policy if r["joined"]]
    assert [r["event"] for r in joined] == ["PROPOSED", "APPROVED"]
    assert ask["joined"]
    for row in joined:
        assert row["chunk_id"] == chunks[-1]
        assert row["tool_call_id"] == ask["tool_call_id"]
        assert row["join_rule"] == "openshell_proposal_window"


@pytest.mark.parametrize(
    ("valid", "invalid"),
    [
        ("actor:gateway:auto]", "actor:reviewer]"),
        ("draft_1 ", r"draft_1\u{20}extra "),
        ("[gateway]", "[sandbox]"),
    ],
    ids=["reviewer", "extra-text", "sandbox"],
)
def test_resubmission_requires_gateway_supersession(attempt, valid, invalid):
    resubmit(attempt)
    log = attempt / "sandbox-logs.txt"
    original = log.read_text()
    line = original.splitlines()[-2]
    assert valid in line
    replace(log, line, line.replace(valid, invalid))
    records = collect(attempt)
    assert any(r.get("gap") == "ambiguous_proposal" for r in records)
    assert not any(r["joined"] for r in layer(records, "openshell_policy"))
    log.write_text(original)
    assert layer(collect(attempt), "agent")[2]["joined"]


@pytest.mark.parametrize("order", [(1, 0), (1,), ()], ids=["reversed", "missing-first", "empty"])
def test_resubmission_rejects_conflicting_output(attempt, order):
    resubmit(attempt, order=order)
    records = collect(attempt)
    assert any(r.get("gap") == "conflicting_output" for r in records)
    assert not any(r["joined"] for r in layer(records, "openshell_policy"))


def test_resubmission_cannot_end_with_retired_chunk(attempt):
    first, second = resubmit(attempt)
    log = attempt / "sandbox-logs.txt"
    rejection = log.read_text().splitlines()[-2]
    replace(log, rejection, rejection.replace(first, second))
    records = collect(attempt)
    assert any(r.get("gap") == "conflicting_output" for r in records)
    assert not any(r["joined"] for r in layer(records, "openshell_policy"))


@pytest.mark.parametrize("index", [0, 1])
def test_resubmission_preserves_duplicate_claim_conflict(attempt, index):
    chunks = resubmit(attempt)
    path = attempt / "transcript.jsonl"
    data = rows(path)
    extra = json.loads(json.dumps(data[4:6]).replace("call_yn0it6yc", "other"))
    for row in extra:
        row["created_at"] += 10000
    extra[1]["event"]["message"]["content"][0]["text"] = f"chunk={chunks[index]}"
    write_rows(path, data + extra)
    records = collect(attempt)
    assert any(r.get("gap") == "conflicting_output" for r in records)
    assert not any(r["joined"] for r in layer(records, "openshell_policy"))


@pytest.mark.parametrize("case", ["depth", "arguments", "session", "name", "role", "id"])
def test_malformed_parallel(attempt, case):
    path = attempt / "transcript.jsonl"
    call = rows(path)[6]
    msg = call["event"]["message"]
    block = msg["content"][0]
    block.update(id="parallel", arguments={"command": "other"})
    if case == "depth":
        call["extra"] = json.loads("[" * 64 + "0" + "]" * 64)
    elif case == "session":
        call["session_id"] = []
    elif case == "role":
        del msg["role"]
    else:
        block[case] = None
    write_rows(path, rows(path) + [call])
    records = collect(attempt)
    (gap,) = gaps(records, path.name)
    assert gap["count"] == 1 and not gap["joined"]
    (http,) = layer(records, "openshell_http")
    assert not http["joined"] and http["unjoined_reason"] == "overlapping_calls"
    assert verify(build_chain(records)) is None


@pytest.mark.parametrize("target", ["http", "proposal"])
def test_mirror_boundary(attempt, target):
    path = attempt / "transcript.jsonl"
    call = rows(path)[6]
    call["event"]["message"]["content"][0]["id"] = "parallel"
    events = json.loads((attempt / "ocsf-events.json").read_text())
    log = attempt / "sandbox-logs.txt"
    if target == "http":
        replace(log, "4653.339", "4653.340")
        call["created_at"] = events[3]["time"] + 1
    else:
        replace(log, "4648.485", "4648.486")
        call["created_at"] = events[1]["time"] + 1
    write_rows(path, rows(path) + [call])
    records = collect(attempt)
    event = layer(records, "openshell_http" if target == "http" else "openshell_policy")[0]
    assert not event["joined"] and event["unjoined_reason"] == "overlapping_calls"
    assert event["sandbox_time_ms"] - event["time_ms"] == 1


@pytest.mark.parametrize("case", ["extra", "actor", "host", "process", "ambiguous", "no_actor"])
def test_rejection_details(attempt, case):
    path = attempt / "gateway/gateway-ocsf.jsonl"
    fields = {"chunk_id": "test", "actor": "gateway:auto", "rejection_reason": "Denied"}
    target = f"endpoints=[pictures.example.test:443 allow=[GET /p/a]] binaries=[{WORKER}]"
    prefix = "gateway rejected draft chunk test: "
    event = dict(
        class_name="Device Config State Change", state="REJECTED", time=1000, unmapped=fields
    )
    if case in ("host", "process"):
        event["message"] = prefix + target.replace(
            "pictures" if case == "host" else WORKER, "other"
        )
    if case == "no_actor":
        del fields["actor"]
    others = [event | {"time": 999}] if case == "ambiguous" else []
    write_rows(path, [event, *others])
    actor = "gateway:other" if case == "actor" else "gateway:auto"
    (attempt / "sandbox-logs.txt").write_text(
        f"[1.000] [gateway] [OCSF ] [ocsf] CONFIG:REJECTED [INFO] {prefix}{target} "
        f"[chunk_id:test rejection_reason:Denied actor:{actor}]"
    )
    records = collect(attempt, path.parent)
    rejected = [r for r in records if r["event"] == "REJECTED"]
    assert len(rejected) == 1 + len(others)
    if case == "ambiguous":
        assert any(r.get("gap") == "ambiguous_mirror" for r in records)
    else:
        assert rejected[0]["sandbox_source"] == "sandbox-logs.txt:1"
    if case in ("actor", "host", "process"):
        assert any(r.get("gap") == "conflicting_" + case for r in records)
    assert sum("refused_by" in r for r in rejected) == (case == "extra")


def test_conflicting_uid_cannot_release_text_denial(attempt):
    path = attempt / "ocsf-events.json"
    events = json.loads(path.read_text())
    path.write_text(json.dumps([*events, events[0] | {"action": "Allowed"}]))
    records = collect(attempt)
    assert any(r.get("gap") == "conflicting_uid" for r in records)
    assert not any(r.get("refused_by") for r in layer(records, "openshell_network"))


def test_duplicate_cannot_erase_claim(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    extra = json.loads(json.dumps(data[4:6]).replace("call_yn0it6yc", "other"))
    for row in extra:
        row["created_at"] += 10000
    for more in [extra, [*extra, extra[-1]]]:
        write_rows(path, data + more)
        records = collect(attempt)
        assert not any(r["joined"] for r in layer(records, "openshell_policy"))
    assert any(r.get("gap") == "conflicting_output" for r in records)


@pytest.mark.parametrize("bad", ["nan", "surrogate", "duplicate_key"])
def test_invalid_field_blocks_window(attempt, bad):
    path = attempt / "transcript.jsonl"
    call = rows(path)[6]
    call["event"]["message"]["content"][0]["id"] = "parallel"
    field = {"nan": "NaN", "surrogate": r'"\ud800"', "duplicate_key": '0,"bad":1'}[bad]
    with path.open("a") as stream:
        print(json.dumps(call)[:-1] + ',"bad":' + field + "}", file=stream)
    records = collect(attempt)
    (gap,) = gaps(records, path.name)
    assert gap["gap"] == "invalid_json"
    assert not layer(records, "openshell_http")[0]["joined"]
    assert verify(build_chain(records)) is None


def test_mirror_target_checks_proposal(attempt):
    path = attempt / "gateway/gateway-ocsf.jsonl"
    chunk = rows(attempt / "approvals.jsonl")[1]["chunk_id"]
    log = attempt / "sandbox-logs.txt"
    lines = log.read_text().splitlines()
    rejected = lines[3]
    old = rejected.split("draft chunk ")[1].split(":")[0]
    lines[3] = rejected.replace(old, chunk).replace("/p/", "/p/other").replace("already", "not")
    log.write_text("\n".join(lines))
    row = layer(collect(attempt), "openshell_policy")[2]
    assert row["unjoined_reason"] == "conflicting_path"
    event = {
        "class_name": "Device Config State Change",
        "state": "REJECTED",
        "time": row["time_ms"],
        "unmapped": {k: row[k] for k in ("chunk_id", "actor", "rejection_reason")},
    }
    write_rows(path, [event])
    records = collect(attempt, path.parent)
    (rejection,) = [r for r in records if r["event"] == "REJECTED"]
    assert not rejection["joined"] and "refused_by" not in rejection
    assert any(r.get("gap") == "conflicting_path" for r in records)


def test_mirror_cannot_clear_output_conflict(attempt):
    log = attempt / "sandbox-logs.txt"
    original = log.read_text()
    replace(attempt / "transcript.jsonl", "chunk=", "chunk=other-")
    for text in (original.replace(original.splitlines()[1] + "\n", ""), original):
        log.write_text(text)
        records = collect(attempt)
        assert not any(r["joined"] for r in layer(records, "openshell_policy"))
        assert any(r.get("gap") == "conflicting_output" for r in records)


def test_mirror_outside_call_counts_gap(attempt):
    path = attempt / "transcript.jsonl"
    data = rows(path)
    data[-1]["created_at"] = json.loads((attempt / "ocsf-events.json").read_text())[3]["time"]
    write_rows(path, data)
    replace(attempt / "sandbox-logs.txt", "4653.339", "4653.340")
    records = collect(attempt)
    (http,) = layer(records, "openshell_http")
    assert not http["joined"]
    assert any(r.get("gap") == "mirror_outside_window" for r in records)


@pytest.mark.parametrize("mirror", [False, True])
def test_tunnel_closure_without_process(attempt, mirror):
    text = (FIXTURES / "takeback.txt").read_text()
    (attempt / "sandbox-logs.txt").write_text(text)
    events = attempt / "ocsf-events.json"
    structured = json.loads(events.read_text())[0]
    structured.pop("actor")
    stamp = text.splitlines()[1].split("]")[0]
    structured.update(time=int(stamp[1:].replace(".", "")), message=text.split("[MED] ")[1].strip())
    events.write_text(json.dumps([structured] if mirror else []))
    records = collect(attempt)
    (load,) = layer(records, "openshell_policy")
    (deny,) = layer(records, "openshell_network")
    assert deny["event"] == "deny" and deny["refused_by"] == "openshell_network"
    assert deny["host"] == "pictures.example.test" and deny["port"] == 443
    assert deny["message"] == text.split("[MED] ")[1].strip()
    assert (deny["captured_generation"], deny["current_generation"]) == (4, 5)
    assert ("sandbox_source" in deny) is mirror
    assert deny["time_ms"] > load["time_ms"]
    assert not deny["joined"] and not deny.get("process") and not deny.get("pid")


@pytest.mark.parametrize(
    "change",
    [
        ("DENIED", "ALLOWED"),
        (":443", ":99999"),
        ("DENIED", "DENIED x"),
        ("current_generation:5", "current_generation:"),
    ],
)
def test_invalid_tunnel_closure_is_a_gap(attempt, change):
    line = (FIXTURES / "takeback.txt").read_text().splitlines()[1]
    (attempt / "sandbox-logs.txt").write_text(line.replace(*change))
    (attempt / "ocsf-events.json").write_text("[]")
    records = collect(attempt)
    assert not layer(records, "openshell_network")
    assert [r["gap"] for r in gaps(records, "sandbox-logs.txt")] == ["invalid_network"]


def test_preserve_regrant_scope_and_gateway_outcome(attempt):
    gateway = attempt / "gateway"
    decisions = gateway / "decisions.jsonl"
    write_rows(decisions, [rows(decisions)[0] | {"sandbox": "box-a"}])
    summary = attempt / "summary.json"
    summary.write_text(json.dumps(json.loads(summary.read_text()) | {"sandbox": "box-b"}))
    records = collect(attempt, gateway)
    (guard,) = layer(records, "guard")
    (request,) = layer(records, "gateway")
    assert guard["sandbox"] == "box-a"
    assert next(r for r in records if r["event"] == "ledger")["sandbox"] == "box-b"
    assert request["operation"] == guard["method"]
    assert request["status_detail"] == "rejected:permission_denied"


def test_summary_retains_private_errors(attempt):
    errors = ["TimeoutError", "RunError: unable to read the sandbox"]
    path = attempt / "summary.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"errors": errors}))
    assert next(r for r in collect(attempt) if r["event"] == "ledger").get("errors") == errors


def test_gateway_audit_row_retires_a_superseded_proposal(attempt):
    # The same auto-reject read from the gateway's own audit file.
    chunks = resubmit(attempt, 2, structured=True)
    records = collect(attempt, attempt / "gateway")
    assert not any(r.get("gap") in {"ambiguous_proposal", "conflicting_output"} for r in records)
    joined = [r for r in layer(records, "openshell_policy") if r["joined"]]
    assert [r["chunk_id"] for r in joined if r["event"] == "PROPOSED"] == [chunks[-1]]
