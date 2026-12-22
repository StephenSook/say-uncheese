"""LP21. Only the interceptor configuration differs between runs."""

import hashlib

import grpc
import pytest

from tests.live.gateway_fixture import ASSET, evidence, gateway

pytestmark = pytest.mark.live


def main_identity(stat):
    # OpenShell v0.1.12 crates/openshell-sandbox/src/boundary_server.rs:5158-5159
    # identifies workload PID 1. As in crates/openshell-binary-identity/src/lib.rs:409-429,
    # count from state (field 3) after the last ")" to start time (field 22).
    command, separator, tail = stat.rpartition(") ")
    fields = tail.split()
    if not separator or not command.startswith("1 (") or len(fields) < 20:
        raise ValueError("invalid /proc/1/stat")
    if not fields[19].isdecimal() or int(fields[19]) == 0:
        raise ValueError("invalid PID 1 start time")
    return 1, int(fields[19])


def policy_hash(policy):
    # Hash the full policy, excluding the response revision (v0.1.12 proto/sandbox.proto:471-479).
    return hashlib.sha256(policy.SerializeToString(deterministic=True)).hexdigest()


def run(client, label):
    name = "su-compare"

    def snapshot(phase, *, present=False, floor=0):
        got = client.read(name, present=present, floor=floor)
        result = client.gw.exec(name, "cat", "/proc/1/stat")
        if result.returncode:
            raise AssertionError("CANNOT read the sandbox main process")
        pid, ticks = main_identity(result.stdout)
        digest = policy_hash(got.policy)
        client.record(
            "snapshot",
            mode=label,
            sandbox=name,
            phase=phase,
            pid=pid,
            start_ticks=ticks,
            policy_sha256=digest,
        )
        return (pid, ticks), digest

    client.create(name)
    before, base = snapshot("before_grant")
    client.ledger.grant(ASSET)
    client.allow(name)
    during, granted = snapshot("after_grant", present=True)
    receipt = client.withdraw()
    floor = client.cut(name)
    after, restored = snapshot("after_take_back", floor=floor)
    assert before == during == after
    assert base == restored
    assert granted != base

    status = client.write(name)
    print(f"LP21 {label} regrant={status.name}")
    client.record("comparison", mode=label, regrant=status.name)
    client.read(name, present=status == grpc.StatusCode.OK, floor=floor)
    if label == "guarded":
        assert client.gw.guarded
        (decision,) = [r for r in client.decisions() if r["decision"] == "deny"]
        assert decision["matched_rule_id"] == f"p-{receipt.revision}"
    return status


def test_stock_vs_guard(tmp_path):
    results = {}
    with evidence("test_stock_vs_guard") as record:
        for label in ("stock", "guarded"):
            with gateway(tmp_path / label, record, guarded=label == "guarded") as client:
                record("arm", mode=label)
                results[label] = run(client, label)
        assert results == {
            "stock": grpc.StatusCode.OK,
            "guarded": grpc.StatusCode.PERMISSION_DENIED,
        }
