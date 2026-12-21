"""LP21. Only the interceptor configuration differs between runs."""

import grpc
import pytest

from tests.live.gateway_fixture import ASSET, evidence, gateway

pytestmark = pytest.mark.live


def run(client, label):
    name = "su-compare"
    client.ledger.grant(ASSET)
    client.create(name)
    client.allow(name)
    receipt = client.withdraw()
    floor = client.cut(name)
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
