"""Reject unrelated gateway responses and decisions in the live proof."""

import json

import grpc
import pytest

from tests.live import test_guarded_gateway as live

REQUEST = 'request{method=POST path="/openshell.v1.OpenShell/UpdateConfig" request_id="call"'
DENY = (
    REQUEST + "}: openshell_gateway_interceptors::runtime: gateway interceptor evaluated "
    'interceptor=withdrawal-guard binding_id=validate-UpdateConfig decision="deny" '
    'log_annotations={"decision_id":"blocked"}\n'
)
RESPONSE = (
    REQUEST + ' rpc.grpc.status_code=7 otel.status_code="ERROR"}: openshell_server::multiplex: '
    "response status=200\n"
)
# The gateway's own warning when the guard cannot answer (format from a live gateway.log).
FAILED_CLOSED = (
    REQUEST + "}: openshell_gateway_interceptors::runtime: gateway interceptor failed closed "
    "interceptor=withdrawal-guard binding_id=validate-UpdateConfig\n"
)


def decision(result, identifier):
    row = {
        "decision": result,
        "decision_id": identifier,
        "binding_id": "validate-UpdateConfig",
        "matched_rule_id": "w-1" if result == "deny" else None,
    }
    return (json.dumps(row) + "\n").encode()


@pytest.mark.parametrize(
    "wrong",
    [
        RESPONSE.replace("call", "other"),
        RESPONSE.replace("UpdateConfig", "GetSandboxConfig"),
        RESPONSE.replace("code=7", "code=70"),
        RESPONSE.replace("request_id", "other_id"),
        "",
    ],
)
def test_denial_needs_the_refused_update_response(tmp_path, wrong):
    (tmp_path / "decisions.jsonl").write_bytes(decision("deny", "blocked"))
    log = tmp_path / "gateway.log"
    log.write_text(DENY + RESPONSE)
    live.assert_refusal(tmp_path, 0, grpc.StatusCode.PERMISSION_DENIED, "w-1")
    log.write_text(DENY + wrong)
    with pytest.raises(AssertionError):
        live.assert_refusal(tmp_path, 0, grpc.StatusCode.PERMISSION_DENIED, "w-1")


def test_each_allow_must_come_from_the_current_update(tmp_path):
    path = tmp_path / "decisions.jsonl"
    before = decision("allow", "settings")
    row = decision("allow", "remove")
    path.write_bytes(before + row)
    live.assert_decision(path, before, "allow")
    for extra in (
        b"",
        row + row,
        row.replace(b"UpdateConfig", b"CreateSandbox"),
        decision("deny", "blocked"),
    ):
        path.write_bytes(before + extra)
        with pytest.raises(AssertionError):
            live.assert_decision(path, before, "allow")


def test_stopped_guard_needs_a_gateway_refusal_without_a_decision(tmp_path):
    path = tmp_path / "decisions.jsonl"
    before = decision("allow", "remove")
    path.write_bytes(before)
    live.assert_decision(path, before, None)
    path.write_bytes(before + decision("deny", "blocked"))
    with pytest.raises(AssertionError):
        live.assert_decision(path, before, None)
    log = tmp_path / "gateway.log"
    # A refusal alone does not prove the guard was down: the gateway must also say it
    # failed closed for that same request.
    log.write_text(RESPONSE)
    with pytest.raises(AssertionError, match="fail-closed warning"):
        live.assert_refusal(tmp_path, 0, grpc.StatusCode.PERMISSION_DENIED, None)
    log.write_text(FAILED_CLOSED + RESPONSE)
    live.assert_refusal(tmp_path, 0, grpc.StatusCode.PERMISSION_DENIED, None)
    with pytest.raises(AssertionError):
        live.assert_refusal(tmp_path, log.stat().st_size, grpc.StatusCode.PERMISSION_DENIED, None)
