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


def assert_denial(evidence: Path, rule_id: str) -> None:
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
                return
    raise AssertionError("gateway.log has no denial annotated with the guard decision ID")


def test_withdraw_blocks_regrant_until_restore(tmp_path):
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
    name = f"su-picture-{os.getpid()}"
    scope = dm.WorkspaceSelector(workspace="default")
    query = sb.GetSandboxConfigRequest(name=name, workspace_scope=scope)
    gw.start()
    try:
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
            removed = stub.UpdateConfig(remove, timeout=20)
            with pytest.raises(grpc.RpcError) as refused:
                stub.UpdateConfig(push, timeout=20)
            assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
            current = stub.GetSandboxConfig(query, timeout=20)
            assert "picture" not in current.policy.network_policies

            assert gw.restore(rule_id, reason="allow picture again") == rule_id
            assert stub.UpdateConfig(push, timeout=20).version > removed.version
            restored = stub.GetSandboxConfig(query, timeout=20)
            assert restored.policy.network_policies["picture"] == picture
    finally:
        report = gw.stop()
        (tmp_path / "teardown.json").write_text(json.dumps(report, indent=2))
    assert not report["errors"], report["errors"]
    assert not gw.leftover_containers()
    assert_denial(evidence, rule_id)
