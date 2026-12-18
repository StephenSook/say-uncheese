"""Review a draft without a network or a real prover."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import grpc
import pytest
import yaml

from services.broker import grants
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb

POLICY = Path(__file__).resolve().parents[2] / "policy"
BASE = POLICY / "boundary/no-photo.yaml"
HOST = "pictures.example.org"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"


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
    endpoint.rules.add().allow.CopyFrom(sb.L7Allow(method="GET", path="/p/card"))
    candidate = read_policy(POLICY / "helper.base.yaml")
    candidate.network_policies[rule.name].CopyFrom(rule)
    return api.PolicyChunk(
        id="a",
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
        chunk.id, chunk.review_token = "ab", "c"
    assert len(bytes.fromhex(before)) == 32
    assert grants.shown_hash(chunk) != before


@pytest.fixture
def gateway(monkeypatch, chunk):
    # Only the test double can return a per-chunk mode with this proto revision.
    def read(request, *, timeout):
        row = SimpleNamespace(**{f.name: getattr(chunk, f.name) for f in chunk.DESCRIPTOR.fields})
        row.analysis_mode = gateway.mode
        return SimpleNamespace(chunks=[row])

    gateway = Mock(mode="agent_authored")
    gateway.GetDraftPolicy.side_effect = read
    gateway.ApproveDraftChunk.return_value = api.ApproveDraftChunkResponse(policy_version=7)
    monkeypatch.setattr(rpc, "OpenShellStub", lambda channel: channel)
    return gateway


@pytest.fixture
def prover(tmp_path):
    program = tmp_path / "prover"
    program.write_text(
        "#!/bin/sh\nset -eu\n"
        '[ "$#" = 4 ] && [ "$1" = check ] && [ "$3" = --boundary ] || exit 2\n'
        'cp "$2" "$0.candidate"\ncp "$4" "$0.boundary"\n'
        'echo "result: within_boundary"\n'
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
    assert shown.summary == f"GET https://{HOST}:443/p/card for the card worker"
    assert shown.shown_sha256 == grants.shown_hash(chunk)
    assert shown.review_token == chunk.review_token
    result = approver.approve("helper", shown.chunk_id, shown.shown_sha256)
    assert result == grants.Approved(policy_version=7)
    assert gateway.GetDraftPolicy.call_count == 2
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
    expected = yaml.safe_load(BASE.read_text())
    expected["network_policies"].update(candidate["network_policies"])
    assert boundary == expected


def refused(result, field):
    assert isinstance(result, grants.Refused)
    assert result.field == field
    assert result.reason and result.fix


@pytest.mark.parametrize("mode", ["mechanistic", "unknown", "absent"])
def test_requires_provenance(approver, gateway, chunk, mode):
    if mode == "absent":
        gateway.GetDraftPolicy.side_effect = None
        gateway.GetDraftPolicy.return_value = api.GetDraftPolicyResponse(chunks=[chunk])
    else:
        gateway.mode = mode
    (shown,) = approver.pending("helper")
    refused(shown.refusal, "analysis_mode")
    refused(approver.approve("helper", chunk.id, shown.shown_sha256), "analysis_mode")
    gateway.ApproveDraftChunk.assert_not_called()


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
        ("advisor_proposed", lambda r: setattr(r.endpoints[0], "advisor_proposed", True)),
    ],
)
def test_narrow_rule(approver, chunk, gateway, field, change):
    change(chunk.proposed_rule)
    check_blocked(approver, gateway, field)


def check_blocked(approver, gateway, field):
    (shown,) = approver.pending("helper")
    refused(shown.refusal, field)
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), field)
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
        "/p/x.jpg",
        "relative",
        "",
        "/p/[a]",
        "/p/\nx",
    ],
)
def test_literal_path(approver, gateway, chunk, path):
    chunk.proposed_rule.endpoints[0].rules[0].allow.path = path
    check_blocked(approver, gateway, "path")


def test_broad_draft(approver, chunk, gateway):
    gateway.mode = "mechanistic"
    chunk.proposed_rule.endpoints[0].ClearField("rules")
    check_blocked(approver, gateway, "rules")


@pytest.mark.parametrize("field", ["approved", "human", "review_token", "note", "analysis_mode"])
def test_extra_keyword(approver, gateway, field):
    refused(approver.approve("helper", "a", "", **{field: True}), field)
    gateway.GetDraftPolicy.assert_not_called()
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize(
    "change", ["token", "candidate", "rule", "mode", "gone", "decided", "duplicate"]
)
def test_review_changed(approver, gateway, chunk, change):
    (shown,) = approver.pending("helper")
    field = "shown_sha256"
    if change == "token":
        chunk.review_token = "changed"
    elif change == "candidate":
        chunk.candidate_effective_policy.process.run_as_user = "changed"
    elif change == "rule":
        chunk.proposed_rule.endpoints[0].rules[0].allow.path = "/p/other"
    elif change == "mode":
        gateway.mode = "mechanistic"
        field = "analysis_mode"
    else:
        field = "chunk_id"
        if change == "decided":
            chunk.status = "approved"
            assert approver.pending("helper") == []
        else:
            gateway.GetDraftPolicy.side_effect = None
            rows = [] if change == "gone" else [chunk, chunk]
            gateway.GetDraftPolicy.return_value = api.GetDraftPolicyResponse(chunks=rows)
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), field)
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
        'echo "result: within_boundary"; exit 1',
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
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), "prover")
    gateway.ApproveDraftChunk.assert_not_called()


def test_race_at_write(approver, gateway):
    (shown,) = approver.pending("helper")
    error = grpc.RpcError()
    error.code = lambda: grpc.StatusCode.FAILED_PRECONDITION
    gateway.ApproveDraftChunk.side_effect = error
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), "review_token")
    gateway.ApproveDraftChunk.assert_called_once()


def test_gateway_unavailable(approver, gateway):
    gateway.GetDraftPolicy.side_effect = grpc.RpcError()
    refused(approver.pending("helper"), "gateway")
    refused(approver.approve("helper", "a", ""), "gateway")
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
    (shown,) = approver.pending("helper")
    refused(approver.approve("helper", chunk.id, shown.shown_sha256), "candidate_effective_policy")
    gateway.ApproveDraftChunk.assert_not_called()


@pytest.mark.parametrize(
    "data", ["", "[", "network_policies: []", "network_policies: {picture: {}}"]
)
def test_bad_boundary(approver, tmp_path, gateway, data):
    base = tmp_path / "bad.yaml"
    base.write_text(data)
    approver.boundary_base = base
    (shown,) = approver.pending("helper")
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), "boundary_base")
    gateway.ApproveDraftChunk.assert_not_called()


def test_conflicting_stderr(approver, gateway, prover):
    (shown,) = approver.pending("helper")
    prover.write_text(
        '#!/bin/sh\necho "result: within_boundary"\necho "result: exceeds_boundary" >&2\n'
    )
    refused(approver.approve("helper", shown.chunk_id, shown.shown_sha256), "prover")
    gateway.ApproveDraftChunk.assert_not_called()


def test_config_cannot_grant_a_binary_pattern(approver, chunk, gateway):
    approver.worker_binary = "/usr/bin/*"
    chunk.proposed_rule.binaries[0].path = approver.worker_binary
    chunk.candidate_effective_policy.network_policies["picture"].CopyFrom(chunk.proposed_rule)
    check_blocked(approver, gateway, "binaries")


def test_normalized_candidate_port(approver, chunk):
    endpoint = chunk.candidate_effective_policy.network_policies["picture"].endpoints[0]
    endpoint.ports.append(endpoint.port)
    endpoint.ClearField("port")
    (shown,) = approver.pending("helper")
    assert shown.refusal is None
    assert isinstance(
        approver.approve("helper", shown.chunk_id, shown.shown_sha256), grants.Approved
    )
