"""Review a draft without a network or a real prover."""

import json
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import grpc
import pytest
import yaml
from google.protobuf import json_format

from services.broker import grants
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb

POLICY = Path(__file__).resolve().parents[2] / "policy"
BASE = POLICY / "boundary/no-photo.yaml"
HOST = "picture.test"
WORKER = "/usr/bin/python3"
PICTURE = "/p/sp07"
CHUNK_ID = "44920282-8b11-4254-9860-d17fe964fdd4"
PROPOSAL = (
    f"CONFIG:PROPOSED [INFO] agent_authored proposal chunk:{CHUNK_ID} "
    f"on picture.test:443 [GET /p/sp07] by /usr/bin/python3 [chunk_id:{CHUNK_ID}]"
)
PROOF = (
    '{"schema_version": 1, "prover_version": "0.1.12", "check": "boundary", '
    '"result": "within_boundary", "exit_code": 0, "counterexample": null, '
    '"reason_code": null, "reason": null}'
)


def log(message=PROPOSAL, source="sandbox", target="ocsf"):
    return api.SandboxLogLine(source=source, level="OCSF", target=target, message=message)


def read_policy(path):
    data = yaml.safe_load(path.read_text())
    data["filesystem"] = data.pop("filesystem_policy")
    for rule in data.get("network_policies", {}).values():
        for endpoint in rule["endpoints"]:
            assert endpoint["enforcement"] == "enforce"
            endpoint["enforcement"] = sb.NETWORK_ENFORCEMENT_MODE_ENFORCE
    return sb.SandboxPolicy(**data)


@pytest.mark.parametrize("path", sorted(POLICY.rglob("*.yaml")), ids=lambda path: path.name)
def test_policy_round_trip(path):
    result = grants.policy_dict(read_policy(path))
    assert yaml.safe_load(yaml.safe_dump(result)) == yaml.safe_load(path.read_text())


@pytest.fixture
def chunk():
    rule = sb.NetworkPolicyRule(name="picture", binaries=[{"path": WORKER}])
    endpoint = rule.endpoints.add(
        host=HOST, port=443, protocol="rest", enforcement=sb.NETWORK_ENFORCEMENT_MODE_ENFORCE
    )
    endpoint.rules.add().allow.CopyFrom(sb.L7Allow(method="GET", path=PICTURE))
    candidate = read_policy(POLICY / "helper.base.yaml")
    candidate.network_policies[rule.name].CopyFrom(rule)
    return api.PolicyChunk(
        id=CHUNK_ID,
        created_time={"seconds": 100, "nanos": 123456789},
        status="pending",
        rule_name=rule.name,
        proposed_rule=rule,
        review_token="bc",
        candidate_effective_policy=candidate,
    )


@pytest.mark.parametrize("part", ["id", "token", "rule", "candidate", "split"])
def test_hash_binds_each_part(chunk, part):
    before = grants.shown_hash(chunk)
    if part == "id":
        chunk.id = "b"
    elif part == "token":
        chunk.review_token = "changed"
    elif part == "rule":
        chunk.proposed_rule.name = "changed"
    elif part == "candidate":
        chunk.candidate_effective_policy.version += 1
    else:
        chunk.id, chunk.review_token = CHUNK_ID + "b", "c"
    assert len(bytes.fromhex(before)) == 32
    assert grants.shown_hash(chunk) != before


META_CHANGES = {
    "rule_name": lambda c: setattr(c, "rule_name", "other"),
    "rationale": lambda c: setattr(c, "rationale", "changed"),
    "security_notes": lambda c: setattr(c, "security_notes", "changed"),
    "confidence": lambda c: setattr(c, "confidence", 0.5),
    "binary": lambda c: setattr(c, "binary", "/usr/bin/other"),
    "stage": lambda c: setattr(c, "stage", "refined"),
    "supersedes": lambda c: setattr(c, "supersedes_chunk_id", "older"),
    "validation_result": lambda c: setattr(c, "validation_result", "changed"),
    "application_error": lambda c: setattr(c, "application_error", "changed"),
    "rejection_reason": lambda c: setattr(c, "rejection_reason", "changed"),
    "status": lambda c: setattr(c, "status", "approved"),
    "created_time": lambda c: setattr(c.created_time, "seconds", 101),
    "first_seen_time": lambda c: setattr(c.first_seen_time, "seconds", 7),
    "decided_time": lambda c: setattr(c.decided_time, "seconds", 7),
    "current_policy": lambda c: setattr(c.current_effective_policy, "version", 9),
    "current_hash": lambda c: setattr(c, "current_effective_policy_hash", "changed"),
    "candidate_hash": lambda c: setattr(c, "candidate_effective_policy_hash", "changed"),
}


@pytest.mark.parametrize("change", sorted(META_CHANGES))
def test_hash_binds_everything_shown(chunk, change):
    before = grants.shown_hash(chunk)
    META_CHANGES[change](chunk)
    assert grants.shown_hash(chunk) != before


COUNTER_CHANGES = {
    "hit_count": lambda c: setattr(c, "hit_count", c.hit_count + 3),
    "last_seen_time": lambda c: setattr(c.last_seen_time, "seconds", 999),
    "denial_summary_ids": lambda c: c.denial_summary_ids.append("d-2"),
}


@pytest.mark.parametrize("change", sorted(COUNTER_CHANGES))
def test_hash_ignores_repeat_counters(chunk, change):
    # The gateway bumps these each time the same denial recurs; a person's view is unchanged.
    before = grants.shown_hash(chunk)
    COUNTER_CHANGES[change](chunk)
    assert grants.shown_hash(chunk) == before


def test_hash_binds_fields_newer_than_our_schema(chunk):
    before = grants.shown_hash(chunk)
    chunk.MergeFromString(bytes([0x9A, 0x06, 0x01]) + b"x")  # field 99, one byte "x"
    assert grants._has_unknown_fields(chunk)
    assert grants.shown_hash(chunk) != before


@pytest.fixture
def gateway(monkeypatch, chunk):
    gateway = Mock()
    gateway.GetDraftPolicy.side_effect = lambda *a, **kw: api.GetDraftPolicyResponse(chunks=[chunk])
    gateway.GetSandboxLogs.return_value = api.GetSandboxLogsResponse(logs=[log()])
    gateway.ApproveDraftChunk.return_value = api.ApproveDraftChunkResponse(policy_version=7)
    monkeypatch.setattr(rpc, "OpenShellStub", lambda channel: channel)
    return gateway


@pytest.fixture
def prover(tmp_path):
    program = tmp_path / "prover"
    program.write_text(
        "#!/bin/sh\nset -eu\n"
        '[ "$#" = 6 ] && [ "$1" = check ] && [ "$3" = --boundary ] || exit 2\n'
        'cp "$2" "$0.candidate"\ncp "$4" "$0.boundary"\n'
        '[ "$5" = -o ] && [ "$6" = json ] || exit 2\n'
        f"echo '{PROOF}'\n"
    )
    program.chmod(0o700)
    return program


@pytest.fixture
def approver(gateway, prover):
    return grants.Approver(
        lambda: nullcontext(gateway),
        sandbox_workspace="cards",
        picture_host=HOST,
        picture_port=443,
        worker_binary=WORKER,
        prover=prover,
        boundary_base=BASE,
    )


def test_approve_exact_review(approver, chunk, gateway, tmp_path):
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    assert shown.chunk_id == chunk.id
    assert shown.summary == f"GET https://{HOST}:443{PICTURE} for the card worker"
    assert shown.shown_sha256 == grants.shown_hash(chunk)
    assert shown.review_token == chunk.review_token
    result = approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE)
    assert result == grants.Approved(policy_version=7)
    assert gateway.GetDraftPolicy.call_count == 3
    for call in gateway.GetDraftPolicy.call_args_list:
        assert call.args[0].sandbox == "helper"
        assert call.args[0].workspace_scope.workspace == "cards"
    gateway.ApproveDraftChunk.assert_called_once()
    request = gateway.ApproveDraftChunk.call_args.args[0]
    assert request.sandbox == "helper"
    assert request.workspace_scope.workspace == "cards"
    assert request.chunk_id == chunk.id
    assert request.review_token == shown.review_token
    assert UUID(request.request_id).version == 4
    candidate = yaml.safe_load((tmp_path / "prover.candidate").read_text())
    boundary = yaml.safe_load((tmp_path / "prover.boundary").read_text())
    assert candidate == grants.policy_dict(chunk.candidate_effective_policy)
    assert boundary == picture_boundary()


def picture_boundary():
    expected = yaml.safe_load(BASE.read_text())
    expected["network_policies"]["picture"] = {
        "name": "picture",
        "endpoints": [
            {
                "host": HOST,
                "port": 443,
                "protocol": "rest",
                "enforcement": "enforce",
                "rules": [{"allow": {"method": "GET", "path": PICTURE}}],
            }
        ],
        "binaries": [{"path": WORKER}],
    }
    return expected


def refused(result, field):
    assert isinstance(result, grants.Refused)
    assert result.field == field
    assert result.reason and result.fix


def test_supervisor_proposal(approver, gateway, chunk):
    gateway.GetSandboxLogs.return_value.logs.extend(
        [log(source="gateway"), log(PROPOSAL.replace(CHUNK_ID, "other"))]
    )
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    assert approver.approve("helper", chunk.id, shown.shown_sha256, PICTURE) == grants.Approved(7)


def test_log_request(approver, gateway, chunk):
    approver.approve("helper", chunk.id, grants.shown_hash(chunk), PICTURE)
    gateway.GetSandboxLogs.assert_called_once()
    request = gateway.GetSandboxLogs.call_args.args[0]
    assert request.sandbox == "helper"
    assert request.workspace_scope.workspace == "cards"
    assert request.sources == ["sandbox"]
    assert request.lines == 2000
    assert request.since_time.seconds == chunk.created_time.seconds - 10
    assert request.since_time.nanos == chunk.created_time.nanos


@pytest.mark.parametrize(
    "logs",
    [
        pytest.param([], id="missing"),
        pytest.param([log(), log()], id="duplicate"),
        pytest.param([log(), log(f"GET /p/{CHUNK_ID}.jpg", target="http")], id="inside-path"),
        pytest.param([log(), log("GET /p/x\n" + PROPOSAL)], id="newline"),
        pytest.param([log(), log("GET " + PROPOSAL)], id="prefix"),
        pytest.param([log("GET /p/" + PROPOSAL)], id="embedded"),
        pytest.param([log(PROPOSAL + " extra")], id="suffix"),
        pytest.param([log(PROPOSAL.replace(CHUNK_ID, "other", 1))], id="first-id"),
        pytest.param([log(PROPOSAL.replace("chunk_id:", "chunk_id:x"))], id="last-id"),
        pytest.param([log(source="gateway")], id="source"),
        pytest.param([log(target="openshell_supervisor")], id="target"),
        pytest.param([log(PROPOSAL.replace(HOST, "other.test"))], id="host"),
        pytest.param([log(PROPOSAL.replace(":443", ":80"))], id="port"),
        pytest.param([log(PROPOSAL.replace("GET", "PUT"))], id="method"),
        pytest.param([log(PROPOSAL.replace(PICTURE, "/p/other"))], id="path"),
        pytest.param([log(PROPOSAL.replace(WORKER, "/bin/sh"))], id="binary"),
        pytest.param([log(), log(PROPOSAL.replace(PICTURE, "/p/other"))], id="conflict"),
    ],
)
def test_requires_provenance(approver, gateway, chunk, logs, tmp_path):
    gateway.GetSandboxLogs.return_value = api.GetSandboxLogsResponse(logs=logs)
    refused(approver.approve("helper", chunk.id, grants.shown_hash(chunk), PICTURE), "provenance")
    assert not (tmp_path / "prover.candidate").exists()
    gateway.ApproveDraftChunk.assert_not_called()


def test_missing_created_time(approver, gateway, chunk):
    chunk.ClearField("created_time")
    check_blocked(approver, gateway, "provenance")
    gateway.GetSandboxLogs.assert_not_called()


def test_pending_checks_each_proposal_once_per_batch(approver, gateway, chunk):
    other = api.PolicyChunk()
    other.CopyFrom(chunk)
    other.id = "other"
    other.created_time.seconds -= 30
    gateway.GetDraftPolicy.side_effect = None
    gateway.GetDraftPolicy.return_value = api.GetDraftPolicyResponse(chunks=[chunk, other])
    first, second = approver.pending("helper")
    assert first.refusal is None
    refused(second.refusal, "provenance")
    gateway.GetSandboxLogs.assert_called_once()
    request = gateway.GetSandboxLogs.call_args.args[0]
    assert request.since_time.seconds == other.created_time.seconds - 10
    gateway.GetSandboxLogs.return_value.logs.append(log(PROPOSAL.replace(CHUNK_ID, other.id)))
    first, second = approver.pending("helper")
    assert first.refusal is None and second.refusal is None
    assert gateway.GetSandboxLogs.call_count == 2


def test_picture_path_required(approver, chunk):
    with pytest.raises(TypeError, match="picture_path"):
        approver.approve("helper", chunk.id, grants.shown_hash(chunk))


@pytest.mark.parametrize("path", ["/p/other", "/p/.hidden", "/p/a/b", "/p/a\n", None, True])
def test_job_path(approver, gateway, chunk, path):
    result = approver.approve("helper", chunk.id, grants.shown_hash(chunk), picture_path=path)
    refused(result, "path")
    gateway.GetSandboxLogs.assert_not_called()
    gateway.ApproveDraftChunk.assert_not_called()


def test_picture_path_cannot_override_job(approver, chunk, gateway):
    with pytest.raises(TypeError, match="picture_path"):
        approver.approve(
            "helper", chunk.id, grants.shown_hash(chunk), "/p/other", **{"picture_path": PICTURE}
        )
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize("path", [PICTURE, "/p/a_b-2.jpg", "/p/" + "9" * 100])
def test_shown_path(approver, gateway, chunk, path):
    chunk.proposed_rule.endpoints[0].rules[0].allow.path = path
    chunk.candidate_effective_policy.network_policies["picture"].CopyFrom(chunk.proposed_rule)
    gateway.GetSandboxLogs.return_value.logs[0].message = PROPOSAL.replace(PICTURE, path)
    (shown,) = approver.pending("helper")
    assert shown.path == path
    assert approver.approve("helper", chunk.id, shown.shown_sha256, path) == grants.Approved(7)


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param(PROOF.replace("boundary", "other", 1), id="check"),
        pytest.param(PROOF.replace("within_boundary", "exceeds_boundary"), id="result"),
        pytest.param(PROOF.replace(": 0", ": 1"), id="exit-code"),
        pytest.param(PROOF.replace(": 0", ": false"), id="boolean"),
        pytest.param(PROOF.replace('"exit_code": 0,', ""), id="missing-code"),
        pytest.param('{"result":"exceeds_boundary",' + PROOF[1:], id="duplicate-key"),
        pytest.param(PROOF + PROOF, id="two-results"),
        pytest.param("[]", id="array"),
    ],
)
def test_json_prover(approver, chunk, prover, invalid):
    assert approver._prove(chunk) is None
    prover.write_text(f"#!/bin/sh\necho '{invalid}'\n")
    refused(approver._prove(chunk), "prover")


def test_prover_gets_only_runtime_settings(approver, chunk, prover, monkeypatch):
    # The prover runs a downloaded binary: it must not inherit deploy secrets or tokens.
    monkeypatch.setenv("SOME_DEPLOY_SECRET", "planted")
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_TOKEN", "planted")
    seen = prover.parent / "prover.env"
    prover.write_text(f"#!/bin/sh\nenv > '{seen}'\necho '{PROOF}'\n")
    assert approver._prove(chunk) is None
    names = {line.split("=", 1)[0] for line in seen.read_text().splitlines() if "=" in line}
    assert "PATH" in names
    assert not names & {"SOME_DEPLOY_SECRET", "SAY_UNCHEESE_PICTURE_TOKEN"}


def test_text_alone_is_not_proof(approver, chunk, prover):
    prover.write_text('#!/bin/sh\necho "result: within_boundary"\necho "coverage: domains=1"\n')
    refused(approver._prove(chunk), "prover")


@pytest.mark.parametrize(
    "field,change",
    [
        ("endpoints", lambda r: r.endpoints.add()),
        ("host", lambda r: setattr(r.endpoints[0], "host", "*.example.org")),
        ("host", lambda r: setattr(r.endpoints[0], "host", "other.example.org")),
        ("port", lambda r: setattr(r.endpoints[0], "port", 80)),
        ("port", lambda r: r.endpoints[0].ports.extend([443, 80])),
        ("rules", lambda r: r.endpoints[0].rules.add()),
        ("method", lambda r: setattr(r.endpoints[0].rules[0].allow, "method", "POST")),
        ("binaries", lambda r: r.binaries.add(path="/bin/sh")),
        ("binaries", lambda r: setattr(r.binaries[0], "path", "/bin/sh")),
        ("binaries", lambda r: r.ClearField("binaries")),
        ("protocol", lambda r: setattr(r.endpoints[0], "protocol", "tcp")),
        ("enforcement", lambda r: r.endpoints[0].ClearField("enforcement")),
        ("tls", lambda r: setattr(r.endpoints[0], "tls", sb.NETWORK_TLS_MODE_SKIP)),
        ("access", lambda r: setattr(r.endpoints[0], "access", sb.NETWORK_ACCESS_PRESET_FULL)),
        ("port", lambda r: (setattr(r.endpoints[0], "port", 80), r.endpoints[0].ports.append(443))),
        # proto3 `uint32 port` has no presence: 0 reads as unset, so no port is named at all.
        ("port", lambda r: setattr(r.endpoints[0], "port", 0)),
        ("port", lambda r: r.endpoints[0].ports.extend([0, 443])),
    ],
)
def test_narrow_rule(approver, chunk, gateway, field, change):
    change(chunk.proposed_rule)
    check_blocked(approver, gateway, field)


def check_blocked(approver, gateway, field):
    (shown,) = approver.pending("helper")
    refused(shown.refusal, field)
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), field)
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize(
    "path",
    [
        "/p/*",
        "/p/?",
        "/p/{id}",
        "/p/%2F",
        "/./p",
        "/p/..",
        "/p//x",
        "/p/",
        "/p/-a",
        "/p/a+b",
        "/p/a/b",
        "/p/" + "a" * 101,
        "/other",
        "relative",
        "",
        "/p/[a]",
        "/p/\nx",
    ],
)
def test_literal_path(approver, gateway, chunk, path):
    chunk.proposed_rule.endpoints[0].rules[0].allow.path = path
    check_blocked(approver, gateway, "path")
    assert approver.pending("helper")[0].path is None


def test_broad_draft(approver, chunk, gateway):
    chunk.proposed_rule.endpoints[0].ClearField("rules")
    check_blocked(approver, gateway, "rules")


@pytest.mark.parametrize("field", ["approved", "human", "review_token", "note", "analysis_mode"])
def test_extra_keyword(approver, gateway, field):
    refused(approver.approve("helper", "a", "", PICTURE, **{field: True}), field)
    gateway.GetDraftPolicy.assert_not_called()
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize(
    "change", ["token", "candidate", "rule", "rationale", "binary", "gone", "decided", "duplicate"]
)
def test_review_changed(approver, gateway, chunk, change):
    (shown,) = approver.pending("helper")
    field = "shown_sha256"
    if change == "rationale":
        chunk.rationale = "changed after it was shown"
    elif change == "binary":
        chunk.binary = "/usr/bin/other"
    elif change == "token":
        chunk.review_token = "changed"
    elif change == "candidate":
        chunk.candidate_effective_policy.process.run_as_user = "changed"
    elif change == "rule":
        chunk.proposed_rule.endpoints[0].rules[0].allow.path = "/p/other"
    else:
        field = "chunk_id"
        if change == "decided":
            chunk.status = "approved"
            assert approver.pending("helper") == []
        else:
            gateway.GetDraftPolicy.side_effect = None
            rows = [] if change == "gone" else [chunk, chunk]
            gateway.GetDraftPolicy.return_value = api.GetDraftPolicyResponse(chunks=rows)
            if change == "duplicate":
                first, second = approver.pending("helper")
                refused(first.refusal, field)
                refused(second.refusal, field)
    gateway.GetSandboxLogs.reset_mock()
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), field)
    gateway.GetSandboxLogs.assert_not_called()
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize(
    "field", ["review_token", "application_error", "candidate_effective_policy"]
)
def test_incomplete_review(approver, chunk, gateway, field):
    if field == "application_error":
        chunk.application_error = "merge failed"
    else:
        chunk.ClearField(field)
    check_blocked(approver, gateway, field)


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(f"echo '{PROOF}'; exit 1", id="process-error"),
        'echo "result: exceeds_boundary"',
        'echo "result: within_boundary"; echo "result: exceeds_boundary"',
        'echo "result: within_boundary extra"',
        "exit 0",
        None,
    ],
)
def test_prover_required(approver, gateway, prover, output):
    (shown,) = approver.pending("helper")
    if output is None:
        prover.unlink()
    else:
        prover.write_text(f"#!/bin/sh\n{output}\n")
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), "prover")
    gateway.ApproveDraftChunk.assert_not_called()


def test_race_at_write(approver, gateway):
    (shown,) = approver.pending("helper")
    error = grpc.RpcError()
    error.code = lambda: grpc.StatusCode.FAILED_PRECONDITION
    gateway.ApproveDraftChunk.side_effect = error
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), "review_token")
    gateway.ApproveDraftChunk.assert_called_once()


@pytest.mark.parametrize("change", ["candidate", "application_error"])
def test_draft_changes_during_proof(approver, gateway, chunk, tmp_path, change):
    before = api.GetDraftPolicyResponse(chunks=[chunk])
    after = api.GetDraftPolicyResponse(chunks=[chunk])
    if change == "candidate":
        after.chunks[0].candidate_effective_policy.version += 1
    else:
        after.chunks[0].application_error = "merge failed"
    gateway.GetDraftPolicy.side_effect = [before, after]
    result = approver.approve("helper", chunk.id, grants.shown_hash(chunk), PICTURE)
    refused(result, "shown_sha256")
    assert (tmp_path / "prover.candidate").is_file()
    gateway.ApproveDraftChunk.assert_not_called()


def test_approval_rpc_error_after_recheck(approver, gateway, chunk):
    error = grpc.RpcError()
    error.code = lambda: grpc.StatusCode.UNAVAILABLE
    gateway.ApproveDraftChunk.side_effect = error
    result = approver.approve("helper", chunk.id, grants.shown_hash(chunk), PICTURE)
    refused(result, "gateway")
    assert gateway.GetDraftPolicy.call_count == 2
    gateway.ApproveDraftChunk.assert_called_once()


def test_log_rpc_error_blocks_review_and_approval(approver, gateway, chunk):
    gateway.GetSandboxLogs.side_effect = grpc.RpcError()
    refused(approver.pending("helper"), "gateway")
    refused(approver.approve("helper", chunk.id, grants.shown_hash(chunk), PICTURE), "gateway")
    gateway.ApproveDraftChunk.assert_not_called()


def test_gateway_unavailable(approver, gateway):
    gateway.GetDraftPolicy.side_effect = grpc.RpcError()
    refused(approver.pending("helper"), "gateway")
    refused(approver.approve("helper", "a", "", PICTURE), "gateway")
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize("change", ["mismatch", "cedar", "unknown", "enum"])
def test_unprovable_candidate(approver, chunk, gateway, change):
    candidate = chunk.candidate_effective_policy
    if change == "mismatch":
        candidate.network_policies["picture"].endpoints[0].host = "other.example.org"
    elif change == "cedar":
        candidate.cedar_policy.source = "forbid"
    elif change == "unknown":
        candidate.MergeFromString(b"\xf8\x07\x01")
    else:
        candidate.network_policies["other"].endpoints.add(enforcement=100)
    check_blocked(approver, gateway, "candidate_effective_policy")


@pytest.mark.parametrize("field", ["proposed_rule", "chunk"])
def test_unknown_review_fields(approver, chunk, gateway, field):
    message = chunk.proposed_rule if field == "proposed_rule" else chunk
    message.MergeFromString(b"\xf8\x07\x01")
    check_blocked(approver, gateway, field)


@pytest.mark.parametrize("change", ["extra-method", "path", "binary", "enforcement"])
def test_converted_rule_must_match_boundary(approver, gateway, chunk, monkeypatch, change):
    convert = grants.policy_dict

    def changed_policy(policy):
        data = convert(policy)
        rule = data["network_policies"][chunk.rule_name]
        endpoint = rule["endpoints"][0]
        if change == "extra-method":
            endpoint["rules"].append({"allow": {"method": "POST", "path": PICTURE}})
        elif change == "path":
            endpoint["rules"][0]["allow"]["path"] = "/p/other"
        elif change == "binary":
            rule["binaries"][0]["path"] = "/bin/sh"
        else:
            del endpoint["enforcement"]
        return data

    monkeypatch.setattr(grants, "policy_dict", changed_policy)
    refused(approver._prove(chunk), "candidate_effective_policy")
    check_blocked(approver, gateway, "candidate_effective_policy")
    assert not approver.prover.with_suffix(".candidate").exists()


@pytest.mark.parametrize(
    "data", ["", "[", "network_policies: []", "network_policies: {picture: {}}"]
)
def test_bad_boundary(approver, tmp_path, gateway, data):
    base = tmp_path / "bad.yaml"
    base.write_text(data)
    approver.boundary_base = base
    (shown,) = approver.pending("helper")
    refused(
        approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), "boundary_base"
    )
    gateway.ApproveDraftChunk.assert_not_called()


def test_conflicting_stderr(approver, gateway, prover):
    (shown,) = approver.pending("helper")
    prover.write_text(f"#!/bin/sh\necho '{PROOF}'\necho 'result: exceeds_boundary' >&2\n")
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE), "prover")
    gateway.ApproveDraftChunk.assert_not_called()


def test_config_cannot_grant_a_binary_pattern(approver, chunk, gateway):
    approver.worker_binary = "/usr/bin/*"
    chunk.proposed_rule.binaries[0].path = approver.worker_binary
    chunk.candidate_effective_policy.network_policies["picture"].CopyFrom(chunk.proposed_rule)
    check_blocked(approver, gateway, "binaries")


def test_zero_scalar_port_beside_ports_is_unset(approver, chunk, gateway):
    # The gateway cannot tell port 0 from no port (proto3 scalar), and `ports` wins when
    # both are set, so a zero scalar beside ports [443] grants only 443.
    for rule in (chunk.proposed_rule, chunk.candidate_effective_policy.network_policies["picture"]):
        rule.endpoints[0].port = 0
        rule.endpoints[0].ports.append(443)
    assert grants._effective_ports(chunk.proposed_rule.endpoints[0]) == [443]
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    assert approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE) == (
        grants.Approved(7)
    )


@pytest.mark.parametrize("extra_live", [False, True], ids=["single", "extra-live"])
def test_normalized_candidate_port(approver, chunk, gateway, prover, tmp_path, extra_live):
    endpoint = chunk.candidate_effective_policy.network_policies["picture"].endpoints[0]
    endpoint.ports.append(endpoint.port)
    endpoint.ClearField("port")
    if extra_live:
        other = chunk.candidate_effective_policy.network_policies["other"]
        other.CopyFrom(chunk.proposed_rule)
        other.name = "other"
        other.endpoints[0].rules[0].allow.path = "/p/other"
        prover.write_text(prover.read_text().replace("within_boundary", "exceeds_boundary"))
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    result = approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE)
    if extra_live:
        refused(result, "prover")
        gateway.ApproveDraftChunk.assert_not_called()
    else:
        assert result == grants.Approved(7)
    candidate = yaml.safe_load((tmp_path / "prover.candidate").read_text())
    assert candidate == grants.policy_dict(chunk.candidate_effective_policy)
    assert (tmp_path / "prover.boundary").read_text() == yaml.safe_dump(picture_boundary())


REAL_DRAFT = Path(__file__).parent / "fixtures/advisor_draft_0_1_12.json"
REAL_HOST = "pictures.example.test"
REAL_WORKER = "/usr/local/libexec/say-uncheese/card-worker"


def real_chunk():
    data = json.loads(REAL_DRAFT.read_text())
    data.pop("_source")
    chunk = json_format.ParseDict(data, api.PolicyChunk())
    chunk.review_token = "bc"
    return chunk


def test_real_advisor_draft_is_approved(monkeypatch, prover, tmp_path):
    chunk = real_chunk()
    ep = chunk.proposed_rule.endpoints[0]
    # The measured shape: the advisor sets both port fields and its provenance marker.
    assert ep.port == 443 and list(ep.ports) == [443] and ep.advisor_proposed
    path = ep.rules[0].allow.path
    proposal = (
        f"CONFIG:PROPOSED [INFO] agent_authored proposal chunk:{chunk.id} "
        f"on {REAL_HOST}:443 [GET {path}] by {REAL_WORKER} [chunk_id:{chunk.id}]"
    )
    gateway = Mock()
    gateway.GetDraftPolicy.side_effect = lambda *a, **kw: api.GetDraftPolicyResponse(chunks=[chunk])
    gateway.GetSandboxLogs.return_value = api.GetSandboxLogsResponse(logs=[log(proposal)])
    gateway.ApproveDraftChunk.return_value = api.ApproveDraftChunkResponse(policy_version=2)
    monkeypatch.setattr(rpc, "OpenShellStub", lambda channel: channel)
    approver = grants.Approver(
        lambda: nullcontext(gateway),
        sandbox_workspace="cards",
        picture_host=REAL_HOST,
        picture_port=443,
        worker_binary=REAL_WORKER,
        prover=prover,
        boundary_base=BASE,
    )
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    assert approver.approve("helper", shown.chunk_id, shown.shown_sha256, path) == grants.Approved(
        policy_version=2
    )
    candidate = yaml.safe_load((tmp_path / "prover.candidate").read_text())
    endpoints = [e for rule in candidate["network_policies"].values() for e in rule["endpoints"]]
    assert len(endpoints) == 2
    for endpoint in endpoints:
        # The prover reports both port fields as unsupported; it gets one form.
        assert "advisor_proposed" not in endpoint and not {"port", "ports"} <= endpoint.keys()


def test_policy_dict_merges_gateway_port_fields():
    policy = sb.SandboxPolicy(version=1)
    rule = policy.network_policies["a"]
    rule.name = "a"
    rule.binaries.add(path=REAL_WORKER)
    one = rule.endpoints.add(host="a.test", port=8091, ports=[8091], advisor_proposed=True)
    one.protocol = "rest"
    two = rule.endpoints.add(host="b.test", port=443, ports=[8443, 443])
    two.protocol = "rest"
    endpoints = grants.policy_dict(policy)["network_policies"]["a"]["endpoints"]
    assert endpoints[0]["port"] == 8091 and "ports" not in endpoints[0]
    assert "advisor_proposed" not in endpoints[0]
    assert endpoints[1]["ports"] == [443, 8443] and "port" not in endpoints[1]


@pytest.mark.parametrize(
    "host",
    [
        "Pictures.example.test",
        "PICTURES.EXAMPLE.TEST",
        "",
        "pict ures.test",
        ".",
        "-",
        "a..b",
        ".x",
        "x.",
        "-x.test",
        "x-.test",
        "localhost",
        "a" * 64 + ".test",
        "pictures.local",
        "pictures.internal",
        "metadata.goog",
        "127.0.0.1",
        "0x7f.1",
    ],
)
def test_picture_host_must_match_what_the_access_tool_sends(prover, host):
    # ask_access.py lowercases the host it proposes; a mixed-case config here would refuse
    # every real draft, so it is refused at construction instead.
    with pytest.raises(ValueError, match="picture_host"):
        grants.Approver(
            lambda: nullcontext(None),
            sandbox_workspace="cards",
            picture_host=host,
            picture_port=443,
            worker_binary=WORKER,
            prover=prover,
            boundary_base=BASE,
        )


def test_repeat_counter_bump_during_approval_is_not_a_change(approver, gateway, chunk):
    (shown,) = approver.pending("helper")
    bumped = api.PolicyChunk()
    bumped.CopyFrom(chunk)
    bumped.hit_count += 1
    bumped.denial_summary_ids.append("d-9")
    reads = iter([chunk, bumped])
    gateway.GetDraftPolicy.side_effect = lambda *a, **k: api.GetDraftPolicyResponse(
        chunks=[next(reads)]
    )
    result = approver.approve("helper", shown.chunk_id, shown.shown_sha256, PICTURE)
    assert result == grants.Approved(7)
