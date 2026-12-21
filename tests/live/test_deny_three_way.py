"""OS01a. Replace a picture policy after withdrawal on a guarded gateway."""

import time

import grpc
import pytest

from services.guard.gen import openshell_pb2 as api
from tests.live.gateway_fixture import ASSET, PICTURE, SCOPE, call, evidence, gateway

pytestmark = pytest.mark.live


def write(client, request, case, expected):
    path, _ = client.gw.decisions_since
    offset = path.stat().st_size
    sent = time.monotonic_ns()
    status, reply = call(client.stub.UpdateConfig, request)
    client.record(
        "UpdateConfig",
        case=case,
        sandbox=request.sandbox,
        sent_ns=sent,
        answered_ns=time.monotonic_ns(),
        status=status.name,
        version=reply.version if reply is not None else None,
    )
    assert status == expected
    (row,) = client.decisions(offset)
    assert row["binding_id"] == "validate-UpdateConfig"
    if expected == grpc.StatusCode.PERMISSION_DENIED:
        assert row["decision"] == "deny"
        assert row["matched_rule_id"] == f"p-{client.ledger.revision}"
    else:
        assert row["decision"] == "allow"
    return reply


def test_deny_three_way(tmp_path):
    with evidence("test_deny_three_way") as record, gateway(tmp_path, record) as client:
        name = "su-picture"
        client.ledger.grant(ASSET)
        client.create(name)
        client.allow(name)
        original = client.read(name, present=True)
        client.withdraw()

        # Replace the policy so removing just the deny would restore access.
        request = api.UpdateConfigRequest(
            sandbox=name, workspace_scope=SCOPE, policy=original.policy
        )
        (ep,) = request.policy.network_policies["picture"].endpoints
        ep.deny_rules.add(method="*", path=PICTURE["path"])
        # The guard treats /photo and /photo/ as one path, so deny both.
        ep.deny_rules.add(method="*", path=PICTURE["path"] + "/")
        accepted = write(client, request, "covered", grpc.StatusCode.OK)
        saved = client.read(name, floor=accepted.version)
        (picture,) = saved.policy.network_policies["picture"].endpoints
        assert picture.rules == ep.rules and picture.deny_rules == ep.deny_rules

        ep.ClearField("deny_rules")
        write(client, request, "restored", grpc.StatusCode.PERMISSION_DENIED)
        unchanged = client.read(name, floor=saved.version)
        assert unchanged.policy == saved.policy

        request.policy.CopyFrom(saved.policy)
        other = request.policy.network_policies["other"]
        other.CopyFrom(original.policy.network_policies["picture"])
        other.name = "other"
        other.endpoints[0].host = "other.example.org"
        accepted = write(client, request, "unrelated", grpc.StatusCode.OK)
        final = client.read(name, floor=accepted.version)
        (unrelated,) = final.policy.network_policies["other"].endpoints
        assert unrelated.host == "other.example.org" and unrelated.rules == picture.rules
