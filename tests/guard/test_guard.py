import argparse
import json
import re
import tomllib
from datetime import datetime
from pathlib import Path

import grpc
import pytest
from google.protobuf.json_format import MessageToDict

from services.guard import ledger_adapter as ledger
from services.guard.gen import gateway_interceptor_pb2 as pb
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb

BASE = "openshell.gateway-interceptor.contract"
SERVICE = "openshell.v1.OpenShell"
BLOCK = ledger.Rule("media.example", 443, "GET", "/albums/7/photo")
ENFORCE = sb.NETWORK_ENFORCEMENT_MODE_ENFORCE
DECISION_ID = re.compile(r"[0-9a-f]{32}")


def annotations(reply):
    """The reply's annotations after checking and removing the per-decision join id."""
    found = dict(reply.log_annotations)
    assert DECISION_ID.fullmatch(found.pop("decision_id", ""))
    return found


def describe(major=1, supported=(BASE,), required=(BASE,)):
    request = pb.DescribeRequest()
    request.gateway.protocol_version.major = major
    request.gateway.protocol_version.minor = 2
    request.gateway.supported_capabilities.extend(supported)
    request.gateway.required_capabilities.extend(required)
    return request


def test_describe(client):
    manifest = client.Describe(describe())
    assert manifest.name == "withdrawal-guard"
    assert manifest.failure_policy == "fail_closed"
    assert not manifest.provider_profiles
    meta = manifest.extension
    assert (meta.protocol_version.major, meta.protocol_version.minor) == (1, 0)
    assert BASE in meta.supported_capabilities
    methods = (
        "UpdateConfig",
        "CreateSandbox",
        "StartSandbox",
        "ResumeSandbox",
        "SubmitPolicyAnalysis",
        "ApproveDraftChunk",
        "ApproveAllDraftChunks",
        "EditDraftChunk",
        "UndoDraftChunk",
        "AttachSandboxProvider",
        "CreateProvider",
        "UpdateProvider",
        "UpdateProviderProfiles",
        "ImportProviderProfiles",
        "ConfigureProviderRefresh",
        "RotateProviderCredential",
        "DeleteProviderRefresh",
    )
    routes = {f"{SERVICE}/{name}" for name in methods} | {
        "openshell.v1.SandboxUpdates/UpdateSandbox"
    }
    expected = {
        (route, (pb.GATEWAY_INTERCEPTOR_PHASE_VALIDATE,), "fail_closed") for route in routes
    }
    assert len({b.selector.rpc for b in manifest.bindings}) == len(manifest.bindings)
    assert len(manifest.bindings) == len({b.id for b in manifest.bindings}) == len(expected)
    assert {
        (b.selector.rpc, tuple(b.phases), b.failure_policy) for b in manifest.bindings
    } == expected
    with pytest.raises(grpc.RpcError) as err:
        client.SnapshotProviderProfiles(pb.ProviderProfileSnapshotRequest())
    assert err.value.code() == grpc.StatusCode.UNIMPLEMENTED


@pytest.mark.parametrize(
    "request_msg",
    [
        pb.DescribeRequest(),
        describe(2),
        describe(supported=()),
        describe(required=("unknown",)),
    ],
)
def test_incompatible_peer(client, request_msg):
    with pytest.raises(grpc.RpcError) as err:
        client.Describe(request_msg)
    assert err.value.code() == grpc.StatusCode.FAILED_PRECONDITION


def test_documented_gateway_registration(client):
    from services.guard.guard import listen_address

    block = (Path(__file__).resolve().parents[2] / "services/guard/manifest.toml").read_text()
    (config,) = tomllib.loads(block)["openshell"]["gateway"]["interceptors"]
    manifest = client.Describe(describe())
    assert config["name"] == manifest.name
    assert config["binding_policy"] == "exact"
    assert config["failure_policy"] == manifest.failure_policy
    assert listen_address(config["grpc_endpoint"]).startswith("unix:///")
    assert "allow_insecure_transport" not in config
    declared = [
        (
            b.selector.rpc,
            pb.GatewayInterceptorPhase.Name(p).removeprefix("GATEWAY_INTERCEPTOR_PHASE_").lower(),
        )
        for b in manifest.bindings
        for p in b.phases
    ]
    configured = [(b["rpc"], p) for b in config["bindings"] for p in b["phases"]]
    assert sorted(declared) == sorted(configured)


def network(path=BLOCK.path, method=BLOCK.method, host=BLOCK.host, port=BLOCK.port):
    rule = sb.NetworkPolicyRule(name="album")
    endpoint = rule.endpoints.add(host=host, port=port, protocol="rest", enforcement=ENFORCE)
    endpoint.rules.add(allow=sb.L7Allow(method=method, path=path))
    return rule


def update(*rules):
    request = api.UpdateConfigRequest(sandbox="returning-helper")
    for i, rule in enumerate(rules):
        request.policy.network_policies[f"entry{i}"].CopyFrom(rule)
    return request


def evaluate(client, operation, current=None):
    method = operation.DESCRIPTOR.name.removesuffix("Request")
    service = "openshell.v1.SandboxUpdates" if method == "UpdateSandbox" else SERVICE
    req = pb.InterceptorEvaluation(
        service=service,
        method=method,
        interceptor_name="withdrawal-guard",
        binding_id=f"validate-{method}",
    )
    req.validate.proposed_operation.update(MessageToDict(operation))
    if current is not None:
        req.validate.current_state.update(MessageToDict(current))
    return client.Evaluate(req)


@pytest.fixture
def withdrawn(state):
    return ledger.change(state, "withdraw", "owner choice", rule=BLOCK)["id"]


def denied(reply, key):
    assert not reply.allowed
    assert reply.status_code == "PERMISSION_DENIED"
    assert f"withdrawn rule {key}." in reply.reason
    assert annotations(reply) == {"withdrawn_rule_id": key, "decision": "deny"}
    assert not reply.patches


def test_live_ledger_and_log(client, state):
    op = update(network())
    op.annotations["note"] = "omit-this"
    assert evaluate(client, op).allowed
    key = ledger.change(state, "withdraw", "private reason", rule=BLOCK)["id"]
    denied(evaluate(client, op), key)
    response = pb.InterceptorEvaluation(
        service=SERVICE, method="UpdateConfig", binding_id="observe-UpdateConfig"
    )
    response.post_commit.committed_response.update(
        MessageToDict(api.UpdateConfigResponse(version=3))
    )
    result = client.Evaluate(response)
    assert result.allowed and not result.reason and not result.patches
    assert annotations(result) == {"decision": "observe"}
    ledger.change(state, "restore", "owner reversed decision", rule_id=key)
    assert evaluate(client, op).allowed
    log = (state.parent / "decisions.jsonl").read_text()
    assert all(
        value not in log for value in ("omit-this", "private reason", BLOCK.host, BLOCK.path)
    )
    records = [json.loads(line) for line in log.splitlines()]
    assert len(records) == 4
    for row, decision, revision in zip(
        records, ("allow", "deny", "observe", "allow"), (0, 2, 2, 3), strict=True
    ):
        assert datetime.fromisoformat(row.pop("time")).tzinfo
        assert DECISION_ID.fullmatch(row.pop("decision_id"))
        # Only binding ids from our own manifest reach the log.
        expected = None if decision == "observe" else "validate-UpdateConfig"
        assert row.pop("binding_id") == expected
        assert row == {
            "method": "UpdateConfig",
            "decision": decision,
            "ledger_revision": revision,
            "phase": "post_commit" if decision == "observe" else "validate",
            "matched_rule_id": key if decision == "deny" else None,
        }


@pytest.mark.parametrize(
    "path",
    [
        BLOCK.path,
        "/albums/",
        "/albums/7",
        "/albums/*/photo",
        "/albums/**",
        "/**/albums/**/photo",
        "**",
    ],
)
def test_broader_and_exact_grants(client, withdrawn, path):
    op = update(network("/safe"), network(path, host="MEDIA.Example"))
    denied(evaluate(client, op), withdrawn)


@pytest.mark.parametrize(
    "other",
    [
        network(host="other.example"),
        network(port=8443),
        network(method="POST"),
        network(path="/albums/70"),
        network(path="/albums/8/**"),
        network(path="/albums/7/Photo"),
    ],
)
def test_other_permissions_remain_available(client, withdrawn, other):
    assert evaluate(client, update(other)).allowed


def test_multiple_endpoints_ports_and_rules(client, withdrawn):
    rule = network("/safe")
    endpoint = rule.endpoints.add(
        host=BLOCK.host, ports=[80, 443], protocol="rest", enforcement=ENFORCE
    )
    endpoint.rules.add(allow=sb.L7Allow(method="POST", path="**"))
    endpoint.rules.add(allow=sb.L7Allow(method="*", path=BLOCK.path))
    denied(evaluate(client, update(rule)), withdrawn)
    endpoint.path = "/elsewhere/**"
    assert evaluate(client, update(rule)).allowed


def test_broad_endpoint_and_read_only(client, withdrawn):
    rule = network("/safe")
    endpoint = rule.endpoints[0]
    endpoint.ClearField("rules")
    endpoint.access = sb.NETWORK_ACCESS_PRESET_READ_ONLY
    denied(evaluate(client, update(rule)), withdrawn)
    endpoint.ClearField("access")
    endpoint.protocol = "tcp"
    denied(evaluate(client, update(rule)), withdrawn)
    audit = network("/safe")
    audit.endpoints[0].ClearField("enforcement")
    denied(evaluate(client, update(audit)), withdrawn)


def test_create_another_sandbox(client, withdrawn):
    request = api.CreateSandboxRequest(name="new-helper", workspace_scope=SCOPE)
    request.spec.policy.CopyFrom(update(network()).policy)
    denied(evaluate(client, request), withdrawn)
    request.spec.policy.CopyFrom(update(network("/safe")).policy)
    assert evaluate(client, request).allowed


def test_create_inspects_inherited_global_policy(client, gateway, withdrawn):
    op = api.CreateSandboxRequest(name="new-helper", workspace_scope=SCOPE)
    op.spec.policy.CopyFrom(update(network("/safe")).policy)
    gateway.config.policy.CopyFrom(update(network()).policy)
    assert evaluate(client, op).allowed
    assert gateway.calls == [sb.GetSandboxConfigRequest(name="reference", workspace_scope=SCOPE)]
    gateway.config.policy_source = sb.POLICY_SOURCE_GLOBAL
    denied(evaluate(client, op), withdrawn)
    gateway.config.policy.CopyFrom(op.spec.policy)
    assert evaluate(client, op).allowed
    gateway.config.ClearField("policy_source")
    refused(evaluate(client, op), "CreateSandbox", "--policy-probe")
    gateway.failure = grpc.StatusCode.NOT_FOUND
    refused(evaluate(client, op), "CreateSandbox", "--policy-probe")


def test_merge_operations(client, withdrawn):
    op = api.UpdateConfigRequest(sandbox="helper")
    op.merge_operations.add().remove_rule.rule_name = "album"
    assert evaluate(client, op).allowed
    op.merge_operations.add().add_rule.rule.CopyFrom(network())
    denied(evaluate(client, op), withdrawn)
    op.ClearField("merge_operations")
    add = op.merge_operations.add().add_allow_rules
    add.target.CopyFrom(
        api.L7RuleTarget(rule_name="album", host=BLOCK.host, ports=[443], any_binary=True)
    )
    add.rules.add(allow=sb.L7Allow(method="GET", path="/albums/**"))
    denied(evaluate(client, op), withdrawn)
    add.rules[0].allow.method = "POST"
    assert evaluate(client, op).allowed


SCOPE = {"workspace": "studio"}


def chunk(key, path=BLOCK.path):
    return api.PolicyChunk(
        id=key,
        proposed_rule=network(path),
        status="pending",
        rule_name="album",
        review_token="review-" + key,
        candidate_effective_policy=update(network(path)).policy,
    )


def approve(key):
    return api.ApproveDraftChunkRequest(
        chunk_id=key, sandbox="helper", workspace_scope=SCOPE, review_token="review-" + key
    )


def batch(*keys):
    return api.ApproveAllDraftChunksRequest(
        sandbox="helper",
        workspace_scope=SCOPE,
        approvals=[api.DraftChunkApproval(chunk_id=k, review_token="review-" + k) for k in keys],
    )


@pytest.mark.parametrize("make", [approve, batch])
def test_approval_reads_selected_grants(client, gateway, withdrawn, make, state):
    gateway.draft.chunks.extend([chunk("a"), chunk("b", "/safe")])
    assert evaluate(client, make("b")).allowed
    assert gateway.calls == [api.GetDraftPolicyRequest(sandbox="helper", workspace_scope=SCOPE)]
    denied(evaluate(client, make("a"), chunk("a", "/safe")), withdrawn)
    gateway.draft.chunks[1].candidate_effective_policy.CopyFrom(update(network()).policy)
    denied(evaluate(client, make("b")), withdrawn)
    assert "review-" not in (state.parent / "decisions.jsonl").read_text()


def test_bulk_checks_every_reference(client, gateway, withdrawn):
    gateway.draft.chunks.extend([chunk("a"), chunk("b", "/safe")])
    denied(evaluate(client, batch("b", "a")), withdrawn)
    assert not evaluate(client, batch("b", "b")).allowed
    assert not evaluate(client, batch()).allowed


@pytest.mark.parametrize("make", [approve, batch])
@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "token",
        "duplicate",
        "legacy",
        "status",
        "no_policy",
        "no_rule",
        "host",
        "application_error",
    ],
)
def test_uninspectable_approval(client, gateway, make, problem, withdrawn):
    item = chunk("a", "/safe")
    if problem == "missing":
        item.id = "other"
    elif problem == "token":
        item.review_token = "stale"
    elif problem == "duplicate":
        gateway.draft.chunks.append(item)
    elif problem == "legacy":
        item.ClearField("review_token")
    elif problem == "status":
        item.status = "approved"
    elif problem == "no_policy":
        item.ClearField("candidate_effective_policy")
    elif problem == "no_rule":
        item.ClearField("proposed_rule")
    elif problem == "host":
        item.proposed_rule.endpoints[0].ClearField("host")
    else:
        item.application_error = "invalid"
    gateway.draft.chunks.append(item)
    reply = evaluate(client, make("a"))
    assert not reply.allowed and reply.status_code == "PERMISSION_DENIED"
    assert make("a").DESCRIPTOR.name.removesuffix("Request") in reply.reason


def test_read_failure_is_private(client, gateway, withdrawn):
    gateway.draft.chunks.append(chunk("a", "/safe"))
    for status in (grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.DEADLINE_EXCEEDED):
        gateway.failure = status
        for op in (approve("a"), batch("a")):
            reply = evaluate(client, op)
            assert not reply.allowed and "GetDraftPolicy" in reply.reason
            assert "private" not in reply.reason


def test_rejected_chunk_is_single_only(client, gateway, withdrawn):
    item = chunk("a", "/safe")
    item.status = "rejected"
    gateway.draft.chunks.append(item)
    assert evaluate(client, approve("a")).allowed
    assert not evaluate(client, batch("a")).allowed


def test_global_policy_and_recursive_glob(client, withdrawn):
    op = update(network("/albums/**/7/photo"))
    op.ClearField("sandbox")
    setattr(op, "global", True)
    denied(evaluate(client, op), withdrawn)


def test_uninspectable_cedar_policy(client, withdrawn):
    op = api.UpdateConfigRequest(sandbox="helper")
    op.policy.cedar_policy.SetInParent()
    reply = evaluate(client, op)
    assert not reply.allowed and "Cedar" in reply.reason


@pytest.mark.parametrize(
    "operation", [approve("a"), batch("a"), batch(), api.EditDraftChunkRequest(chunk_id="a")]
)
def test_unknown_chunk_allowed_with_empty_ledger(client, operation, gateway, state):
    reply = evaluate(client, operation, chunk("a", "/safe"))
    assert reply.allowed and not reply.reason
    assert annotations(reply) == {"decision": "allow"}
    assert not gateway.calls
    ledger.change(state, "withdraw", "test", rule=BLOCK)
    reply = evaluate(client, operation, chunk("a", "/safe"))
    assert not reply.allowed and reply.status_code == "PERMISSION_DENIED"
    assert operation.DESCRIPTOR.name.removesuffix("Request") in reply.reason
    assert annotations(reply) == {"decision": "deny"}


def test_empty_ledger_only_parses_bound_requests(client, gateway, monkeypatch):
    from services.guard import matching

    def unexpected(*args):
        raise AssertionError("unexpected endpoint inspection")

    monkeypatch.setattr(matching, "operation_endpoints", unexpected)
    for binding in client.Describe(describe()).bindings:
        service, method = binding.selector.rpc.split("/")
        req = pb.InterceptorEvaluation(service=service, method=method)
        req.validate.proposed_operation.update({"unknownGrant": True})
        refused(client.Evaluate(req), method, "cannot parse")
        operation = matching.REQUESTS[method]()
        field = next(
            f for f in operation.DESCRIPTOR.fields if f.type == f.TYPE_STRING and not f.is_repeated
        )
        setattr(operation, field.name, "example")
        assert evaluate(client, operation).allowed, method
    assert not gateway.calls


def test_withdrawal_between_empty_snapshot_and_decision(client, state, gateway, monkeypatch):
    from services.guard import matching

    inspect = matching.inspect

    def withdraw_after_inspection(*args, **kwargs):
        result = inspect(*args, **kwargs)
        assert result == ("", "")
        ledger.change(state, "withdraw", "test", rule=BLOCK)
        return result

    monkeypatch.setattr(matching, "inspect", withdraw_after_inspection)
    refused(evaluate(client, approve("a")), "ApproveDraftChunk", "retry")
    assert not gateway.calls


def test_edit_uses_replacement(client, withdrawn):
    edit = api.EditDraftChunkRequest(sandbox="helper", chunk_id="a", proposed_rule=network())
    denied(evaluate(client, edit, chunk("a", "/safe")), withdrawn)
    edit.proposed_rule.CopyFrom(network("/safe"))
    assert evaluate(client, edit, chunk("a")).allowed


@pytest.mark.parametrize("problem", ["log", "corrupt", "missing"])
def test_storage_failure_aborts_rpc(client, state, withdrawn, problem):
    if problem == "log":
        (state.parent / "decisions.jsonl").mkdir()
    elif problem == "corrupt":
        state.write_text("invalid")
    else:
        state.unlink()
    with pytest.raises(grpc.RpcError) as err:
        evaluate(client, update(network("/safe")))
    assert err.value.code() == grpc.StatusCode.INTERNAL


def test_listen_addresses():
    from services.guard.guard import listen_address

    for address in ("unix:///tmp/guard.sock", "127.0.0.1:5050"):
        assert listen_address(address) == address
    for address in ("unix://relative", "0.0.0.0:5050", "127.0.0.1:65536"):
        with pytest.raises(argparse.ArgumentTypeError):
            listen_address(address)


def refused(reply, method, fix):
    assert not reply.allowed and reply.status_code == "PERMISSION_DENIED"
    assert method in reply.reason and fix in reply.reason
    assert annotations(reply) == {"decision": "deny"}
    assert not reply.patches


def test_update_sandbox_workload_and_metadata(client, withdrawn):
    op = api.UpdateSandboxRequest(name="helper", expected_resource_version=1, workspace_scope=SCOPE)
    # No fields resumes an unknown pending change.
    refused(evaluate(client, op), "UpdateSandbox", "labels")
    op.labels.values["team"] = "photos"
    assert evaluate(client, op).allowed
    op.annotations.values["purpose"] = "archive"
    assert evaluate(client, op).allowed
    op.environment.values["API_URL"] = "https://media.example/albums/7/photo"
    refused(evaluate(client, op), "UpdateSandbox", "labels")
    op.ClearField("environment")
    op.command.argv.extend(["album-viewer", BLOCK.path])
    refused(evaluate(client, op), "UpdateSandbox", "labels")
    op.ClearField("command")
    op.image = "gallery:old"
    refused(evaluate(client, op), "UpdateSandbox", "labels")


def test_update_sandbox_rejects_wrong_service(client):
    req = pb.InterceptorEvaluation(service=SERVICE, method="UpdateSandbox")
    req.validate.proposed_operation.update({"name": "helper"})
    with pytest.raises(grpc.RpcError) as exc:
        client.Evaluate(req)
    assert exc.value.code() == grpc.StatusCode.INVALID_ARGUMENT


@pytest.mark.parametrize("make", [api.StartSandboxRequest, api.ResumeSandboxRequest])
def test_reactivation_reads_effective_policy(client, gateway, withdrawn, make):
    op = make(name="helper", workspace_scope=SCOPE)
    if isinstance(op, api.ResumeSandboxRequest):
        op.restart_if_restore_fails = True
    method = op.DESCRIPTOR.name.removesuffix("Request")
    gateway.config.configuration_admitted = False
    refused(evaluate(client, op), method, "GetSandboxConfig")
    gateway.config.configuration_admitted = True
    gateway.config.ClearField("policy")
    refused(evaluate(client, op), method, "GetSandboxConfig")
    gateway.config.policy.CopyFrom(update(network()).policy)
    denied(evaluate(client, op), withdrawn)
    gateway.config.policy.CopyFrom(update(network("/safe")).policy)
    assert evaluate(client, op).allowed
    assert gateway.calls[-1] == sb.GetSandboxConfigRequest(name="helper", workspace_scope=SCOPE)
    gateway.failure = grpc.StatusCode.UNAVAILABLE
    refused(evaluate(client, op), method, "GetSandboxConfig")


def test_undo_removes_approved_grant_without_reads(client, gateway, withdrawn):
    op = api.UndoDraftChunkRequest(chunk_id="a", sandbox="helper", workspace_scope=SCOPE)
    item = gateway.draft.chunks.add()
    item.CopyFrom(chunk("a"))
    item.status = "approved"
    assert evaluate(client, op).allowed
    assert not gateway.calls


def test_submit_policy_analysis(client, withdrawn):
    op = api.SubmitPolicyAnalysisRequest(
        name="helper", workspace_scope=SCOPE, analysis_mode="agent_authored"
    )
    op.proposed_chunks.add(rule_name="safe", proposed_rule=network("/safe"))
    assert evaluate(client, op).allowed
    second = op.proposed_chunks.add(rule_name="album", proposed_rule=network())
    denied(evaluate(client, op), withdrawn)
    second.proposed_rule.CopyFrom(network("/elsewhere"))
    second.candidate_effective_policy.CopyFrom(update(network()).policy)
    denied(evaluate(client, op), withdrawn)
    second.ClearField("candidate_effective_policy")
    op.analysis_mode = "mechanistic"
    second.proposed_rule.CopyFrom(network(host="other.example"))
    assert evaluate(client, op).allowed
    second.proposed_rule.CopyFrom(network())
    denied(evaluate(client, op), withdrawn)
    op.ClearField("proposed_chunks")
    op.network_activity_summaries.add()
    assert evaluate(client, op).allowed


def profile_item(name, path):
    return api.ProviderProfileImportItem(
        profile=api.ProviderProfile(id=name, endpoints=network(path).endpoints)
    )


def test_import_provider_profiles(client, withdrawn):
    op = api.ImportProviderProfilesRequest(workspace_scope=SCOPE)
    op.profiles.append(profile_item("safe", "/safe"))
    assert evaluate(client, op).allowed
    op.profiles.append(profile_item("album", BLOCK.path))
    denied(evaluate(client, op), withdrawn)
    op.profiles[1].ClearField("profile")
    refused(evaluate(client, op), "ImportProviderProfiles", "profile")


def test_update_provider_profiles(client, withdrawn):
    op = api.UpdateProviderProfilesRequest(
        id="album",
        expected_resource_version=1,
        workspace_scope=SCOPE,
        profile=profile_item("album", BLOCK.path),
    )
    denied(evaluate(client, op), withdrawn)
    op.profile.CopyFrom(profile_item("album", "/safe"))
    assert evaluate(client, op).allowed


@pytest.mark.parametrize(
    "op",
    [
        api.AttachSandboxProviderRequest(
            sandbox="helper", provider="album", expected_resource_version=1
        ),
        api.CreateProviderRequest(provider={"metadata": {"name": "album"}, "type": "media"}),
        api.UpdateProviderRequest(
            provider={
                "metadata": {"name": "album", "resource_version": 1},
                "type": "media",
                "profile_workspace": "studio",
                "config": {"MEDIA_BASE_URL": "https://media.example"},
            }
        ),
        api.ConfigureProviderRefreshRequest(
            provider="album",
            credential_key="MEDIA_KEY",
            strategy=api.PROVIDER_CREDENTIAL_REFRESH_STRATEGY_EXTERNAL,
        ),
        api.RotateProviderCredentialRequest(provider="album", credential_key="MEDIA_KEY"),
        api.DeleteProviderRefreshRequest(provider="album", credential_key="MEDIA_KEY"),
    ],
    ids=lambda op: op.DESCRIPTOR.name,
)
def test_opaque_provider_reference(client, state, withdrawn, op):
    # The operator knows album supplies the withdrawn grant. The wire request
    # contains no trustworthy endpoint list, even for an unrelated provider.
    op.workspace_scope.workspace = "studio"
    method = op.DESCRIPTOR.name.removesuffix("Request")
    refused(evaluate(client, op), method, "defer")
    if isinstance(op.provider, str):
        op.provider = "unrelated"
    else:
        op.provider.metadata.name = "unrelated"
    refused(evaluate(client, op), method, "defer")
    ledger.change(state, "restore", "owner decision", rule_id=withdrawn)
    assert evaluate(client, op).allowed


def test_indirect_and_wildcard_grants(client, withdrawn):
    create = api.CreateSandboxRequest(name="helper", workspace_scope=SCOPE)
    refused(evaluate(client, create), "CreateSandbox", "explicit")
    create.spec.policy.CopyFrom(update(network("/safe")).policy)
    create.spec.providers.append("album")
    refused(evaluate(client, create), "CreateSandbox", "providers")
    for host in ("*.example", "**.example", "MEDIA.EXAMPLE."):
        denied(evaluate(client, update(network(host=host))), withdrawn)
    op = api.UpdateConfigRequest(setting_key="policy", delete_setting=True)
    setattr(op, "global", True)
    refused(evaluate(client, op), "UpdateConfig", "replace")
    op.setting_key = "ocsf_json_enabled"
    assert evaluate(client, op).allowed


def test_no_reader_or_untrusted_snapshot(withdrawn):
    from services.guard import matching

    validation = pb.ValidateEvaluation()
    validation.proposed_operation.update(MessageToDict(approve("a")))
    validation.current_state.update(MessageToDict(chunk("a", "/safe")))
    reason, key = matching.inspect("ApproveDraftChunk", validation, {withdrawn: [BLOCK]})
    assert not key and "GetDraftPolicy" in reason
    validation.proposed_operation.update({"proposedRule": MessageToDict(network("/safe"))})
    reason, key = matching.inspect("ApproveDraftChunk", validation, {withdrawn: [BLOCK]})
    assert not key and "cannot parse" in reason


def test_missing_and_unknown_fields_fail_closed(client, withdrawn):
    for binding in client.Describe(describe()).bindings:
        service, method = binding.selector.rpc.split("/")
        req = pb.InterceptorEvaluation(service=service, method=method)
        req.validate.SetInParent()
        refused(client.Evaluate(req), method, "supply")
        req.validate.proposed_operation.update({"unknownGrant": True})
        refused(client.Evaluate(req), method, "v0.1.12")


def test_decision_id_joins_gateway_log(client, state):
    # The gateway logs its own request_id beside our annotations; the decision_id
    # is the join key between that gateway line and our decisions.jsonl row.
    op = update(network())
    replies = [evaluate(client, op), evaluate(client, op)]
    ledger.change(state, "withdraw", "test", rule=BLOCK)
    replies.append(evaluate(client, op))
    observe = pb.InterceptorEvaluation(
        service=SERVICE, method="UpdateConfig", binding_id="observe-UpdateConfig"
    )
    observe.post_commit.committed_response.update(
        MessageToDict(api.UpdateConfigResponse(version=3))
    )
    replies.append(client.Evaluate(observe))
    ids = [reply.log_annotations["decision_id"] for reply in replies]
    # Two allows in a row must still get two different ids.
    assert all(DECISION_ID.fullmatch(i) for i in ids) and len(set(ids)) == 4
    rows = [
        json.loads(line) for line in (state.parent / "decisions.jsonl").read_text().splitlines()
    ]
    assert [row["decision_id"] for row in rows] == ids
    assert [row["decision"] for row in rows] == ["allow", "allow", "deny", "observe"]
    assert [row["binding_id"] for row in rows] == ["validate-UpdateConfig"] * 3 + [None]


def test_unknown_binding_id_is_not_logged(client, state):
    req = pb.InterceptorEvaluation(
        service=SERVICE,
        method="UpdateConfig",
        interceptor_name="withdrawal-guard",
        binding_id="validate-UpdateConfig token=s3cret",
    )
    req.validate.proposed_operation.update(MessageToDict(update(network())))
    assert client.Evaluate(req).allowed
    log = (state.parent / "decisions.jsonl").read_text()
    assert "s3cret" not in log
    assert json.loads(log)["binding_id"] is None


def test_decision_id_failure_aborts_rpc(client, monkeypatch):
    from services.guard import guard

    def no_entropy(size):
        raise OSError("entropy unavailable")

    monkeypatch.setattr(guard.secrets, "token_hex", no_entropy)
    with pytest.raises(grpc.RpcError) as err:
        evaluate(client, update(network("/safe")))
    assert err.value.code() == grpc.StatusCode.INTERNAL


@pytest.mark.parametrize(
    "port,ports", [(443, [80]), (80, [443])], ids=["port-withdrawn", "ports-withdrawn"]
)
def test_both_port_fields_are_checked(client, withdrawn, port, ports):
    # The gateway stores both fields on real drafts. Whichever field names the
    # withdrawn port, the grant overlaps it.
    rule = network()
    rule.endpoints[0].port = port
    rule.endpoints[0].ports.extend(ports)
    denied(evaluate(client, update(rule)), withdrawn)
