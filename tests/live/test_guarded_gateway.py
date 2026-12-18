"""Re-grant one withdrawn GET through a real OpenShell gateway.

Set SAY_UNCHEESE_PICTURE_HOST and SAY_UNCHEESE_PICTURE_ASSET as for the one-card test.
This checks policy writes without fetching the picture. Needs Docker and OpenShell.

    SAY_UNCHEESE_LIVE=1 .venv/bin/python -B -m pytest -q -m live tests/live/test_guarded_gateway.py
"""

import json
import os
import re
import subprocess
from pathlib import Path

import grpc
import pytest
import yaml

from services.broker.gateway import Gateway, ocsf_records
from services.broker.grants import PICTURE_PATH
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb

pytestmark = pytest.mark.live
REPO = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:guard"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"


def assert_decision(path: Path, before: bytes, expected: str | None) -> None:
    """Only count decisions appended during this call, never settings writes."""
    after = path.read_bytes()
    if expected is None:
        assert after == before, "the stopped guard recorded a decision"
        return
    assert after.startswith(before)
    rows = after[len(before) :].splitlines()
    assert len(rows) == 1
    row = json.loads(rows[0])
    assert row["binding_id"] == "validate-UpdateConfig"
    assert row["decision"] == expected
    assert row["decision_id"]


def assert_denial(evidence: Path, rule_id: str) -> str:
    rows = [
        json.loads(line)
        for line in ocsf_records((evidence / "decisions.jsonl").read_text())
        if line
    ]
    denied = [
        row
        for row in rows
        if row["decision"] == "deny"
        and row["binding_id"] == "validate-UpdateConfig"
        and row["matched_rule_id"] == rule_id
    ]
    assert len(denied) == 1
    decision_id = denied[0]["decision_id"]
    assert isinstance(decision_id, str) and decision_id
    for line in ocsf_records((evidence / "gateway.log").read_text()):
        if not re.search(r'(?:^|\s)decision="deny"(?:\s|$)', line):
            continue
        field = re.search(r"(?:^|\s)log_annotations=", line)
        if field:
            annotations, _ = json.JSONDecoder().raw_decode(line[field.end() :])
            if isinstance(annotations, str):
                annotations = json.loads(annotations)
            if annotations.get("decision_id") == decision_id:
                return line
    raise AssertionError("gateway.log has no denial annotated with the guard decision ID")


UPDATE_REQUEST = re.compile(
    r'request\{method=POST path="/openshell\.v1\.OpenShell/UpdateConfig" request_id="([^"]+)"'
)


def assert_refusal(evidence: Path, offset: int, status: grpc.StatusCode, rule_id: str | None):
    # The gateway assigns a request ID even when the client sends no replay ID.
    assert status == grpc.StatusCode.PERMISSION_DENIED
    lines = ocsf_records((evidence / "gateway.log").read_bytes()[offset:].decode())
    responses = [
        match[1]
        for line in lines
        if "}: openshell_server::multiplex: response " in line
        and re.search(rf"\brpc\.grpc\.status_code={status.value[0]}\b", line)
        and (match := UPDATE_REQUEST.search(line))
    ]
    assert len(responses) == 1, "expected one failed UpdateConfig response from the gateway"
    if rule_id is None:
        assert any(
            "openshell_gateway_interceptors::runtime:" in line
            and "gateway interceptor failed closed" in line
            and "interceptor=withdrawal-guard binding_id=validate-UpdateConfig" in line
            and (request := UPDATE_REQUEST.search(line))
            and request[1] == responses[0]
            for line in lines
        ), "missing fail-closed warning for the denied UpdateConfig request"
    else:
        denial = assert_denial(evidence, rule_id)
        assert denial in lines
        assert "openshell_gateway_interceptors::runtime:" in denial
        assert "interceptor=withdrawal-guard binding_id=validate-UpdateConfig " in denial
        request = UPDATE_REQUEST.search(denial)
        assert request and request[1] == responses[0]


@pytest.mark.parametrize("stop_guard", [False, True], ids=["restore", "guard-down"])
def test_withdraw_blocks_regrant_until_restore(tmp_path, stop_guard):
    host = os.environ.get("SAY_UNCHEESE_PICTURE_HOST")
    path = f"/p/{os.environ.get('SAY_UNCHEESE_PICTURE_ASSET', '')}"
    if not host or not PICTURE_PATH.fullmatch(path):
        pytest.fail("set SAY_UNCHEESE_PICTURE_HOST and SAY_UNCHEESE_PICTURE_ASSET")
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE,
         "--build-arg", f"PICTURE_HOST={host}", str(REPO / "sandbox")],
        check=True, capture_output=True, text=True, timeout=1800,
    )  # fmt: skip
    policy = yaml.safe_load((REPO / "policy/helper.base.yaml").read_text())
    policy["network_policies"]["picture"] = {
        "name": "picture",
        "binaries": [{"path": WORKER}],
        "endpoints": [
            {
                "host": host,
                "port": 443,
                "protocol": "rest",
                "enforcement": "enforce",
                "rules": [{"allow": {"method": "GET", "path": path}}],
            }
        ],
    }
    grant = tmp_path / "grant.yaml"
    grant.write_text(yaml.safe_dump(policy))
    evidence = tmp_path / "gateway"
    gw = Gateway(name="su-guard", evidence=evidence, guard_ledger=tmp_path / "private/ledger.db")
    if stop_guard:
        # Global settings deletes also use UpdateConfig. Leave none to delete after guard loss.
        gw.settings.clear()
    decisions = gw.guard_ledger.with_name("decisions.jsonl")
    name = f"su-picture-{os.getpid()}"
    scope = dm.WorkspaceSelector(workspace="default")
    query = sb.GetSandboxConfigRequest(name=name, workspace_scope=scope)
    gw.start()
    try:
        assert gw.guarded
        gw.create_sandbox(name, IMAGE, grant)
        with gw.channel() as channel:
            stub = rpc.OpenShellStub(channel)
            initial = stub.GetSandboxConfig(query, timeout=20)
            assert "picture" in initial.policy.network_policies
            picture = initial.policy.network_policies["picture"]
            (endpoint,) = picture.endpoints
            (rule,) = endpoint.rules
            assert (endpoint.host, rule.allow.method, rule.allow.path) == (host, "GET", path)
            push = api.UpdateConfigRequest(sandbox=name, workspace_scope=scope)
            add = push.merge_operations.add().add_rule
            add.rule_name = "picture"
            add.rule.CopyFrom(picture)
            rule_id = gw.withdraw(host, 443, "GET", path, reason="take back picture")

            # Remove the grant so the next write would change policy.
            remove = api.UpdateConfigRequest(sandbox=name, workspace_scope=scope)
            remove.merge_operations.add().remove_rule.rule_name = "picture"
            before = decisions.read_bytes()
            removed = stub.UpdateConfig(remove, timeout=20)
            assert_decision(decisions, before, "allow")
            assert "picture" not in stub.GetSandboxConfig(query, timeout=20).policy.network_policies
            assert gw.guarded
            if stop_guard:
                assert gw._guard is not None
                gw._terminate(gw._guard)
                assert gw._guard.poll() is not None and not gw.guard_alive()

            before = decisions.read_bytes()
            offset = (gw.state / "gateway.log").stat().st_size
            with pytest.raises(grpc.RpcError) as refused:
                stub.UpdateConfig(push, timeout=20)
            status = refused.value.code()
            assert_decision(decisions, before, None if stop_guard else "deny")
            current = stub.GetSandboxConfig(query, timeout=20)
            assert "picture" not in current.policy.network_policies
            assert status == grpc.StatusCode.PERMISSION_DENIED
            if not stop_guard:
                assert gw.restore(rule_id, reason="allow picture again") == rule_id
                before = decisions.read_bytes()
                assert stub.UpdateConfig(push, timeout=20).version > removed.version
                assert_decision(decisions, before, "allow")
                restored = stub.GetSandboxConfig(query, timeout=20)
                assert restored.policy.network_policies["picture"] == picture
    finally:
        report = gw.stop()
        (tmp_path / "teardown.json").write_text(json.dumps(report, indent=2))
    assert not report["errors"], report["errors"]
    assert not gw.leftover_containers()
    assert_refusal(evidence, offset, status, None if stop_guard else rule_id)
