"""Offline controls for the live tests. Nothing here starts a gateway."""

import json
from contextlib import closing

import pytest

from services.guard import guard, ledger_adapter
from services.ledger import Ledger
from tests.guard.conftest import Context, MemoryChannel
from tests.guard.test_guard import evaluate
from tests.live import gateway_fixture as live


def test_scripted_grant_matches_the_real_withdrawal(tmp_path):
    path = tmp_path / "ledger.db"
    with closing(Ledger(path)) as ledger:
        live.prepare(ledger, ["card"])
        receipt = ledger.take_back(live.ASSET, rule=live.PICTURE)
        assert len(receipt.replacements) == 1
    channel = MemoryChannel()
    guard.rpc.add_GatewayInterceptorServicer_to_server(guard.Guard(path), channel)
    client = guard.rpc.GatewayInterceptorStub(channel)
    with ledger_adapter.locked(path) as state:
        (rule_id,) = state.rules
    assert evaluate(client, live.grant("other", "/p/other")).allowed
    denied = evaluate(client, live.grant("helper"))
    assert not denied.allowed
    assert denied.log_annotations["withdrawn_rule_id"] == rule_id


def test_failed_run_keeps_partial_evidence(tmp_path):
    with pytest.raises(RuntimeError):
        with live.evidence("test_control", tmp_path) as record:
            record("observed", version=7)
            raise RuntimeError("discard this private detail")
    (path,) = tmp_path.glob("*Z/test_control.json")
    saved = json.loads(path.read_text())
    assert saved["outcome"] == "failed"
    assert saved["events"][0]["version"] == 7
    assert "private" not in path.read_text()


def test_agreement_needs_two_clean_reads_after_the_push():
    from tests.live.test_late_commit import check_agreement

    rows = [(0.0, 2, ["picture"]), (1.0, 3, []), (3.0, 3, [])]
    check_agreement(rows, 3)
    for bad in (
        rows[:-1],
        [*rows[:-1], (2.99, 3, [])],
        [*rows[:-1], (3.0, 4, [])],
        [*rows[:-1], (3.0, 3, ["picture"])],
    ):
        with pytest.raises(AssertionError):
            check_agreement(bad, 3)


def test_process_start_must_come_from_the_network_actor():
    from tests.live.test_fresh_process_retry import identity

    actor = {"pid": 31, "created_time": 125}
    event = {"actor": {"process": actor}, "time": 130}
    assert identity(event) == (31, 125)
    del actor["created_time"]
    with pytest.raises(AssertionError, match="CANNOT"):
        identity(event)


def test_ocsf_export_drops_auth_and_unrelated_payloads():
    event = {
        "class_name": "Network Activity",
        "time": 250,
        "actor": {"process": {"pid": 8, "created_time": 200, "cmd_line": "private"}},
        "dst_endpoint": {"domain": "host.openshell.internal", "port": 8092},
        "message": "private",
        "unmapped": {"headers": "private"},
    }
    row = live.observation(event)
    assert row["time"] == 250 and row["pid"] == 8 and row["created_time"] == 200
    assert "private" not in json.dumps(row)


def test_delayed_reply_uses_the_guards_original_decision(tmp_path, monkeypatch):
    from tests.live.test_late_commit import Relay

    monkeypatch.setattr(Context, "time_remaining", lambda self: 1, raising=False)
    path = tmp_path / "ledger.db"
    with closing(Ledger(path)) as db:
        db.grant(live.ASSET)
        channel = MemoryChannel()
        guard.rpc.add_GatewayInterceptorServicer_to_server(guard.Guard(path), channel)
        relay = Relay(channel)
        seen = []

        def withdraw(decision):
            seen.append(decision)
            db.take_back(live.ASSET, rule=live.PICTURE)

        relay.before_reply = withdraw
        forward = MemoryChannel()
        guard.rpc.add_GatewayInterceptorServicer_to_server(relay, forward)
        client = guard.rpc.GatewayInterceptorStub(forward)
        allowed = evaluate(client, live.grant("su-late"))
        assert allowed.allowed and seen == [allowed.log_annotations["decision_id"]]
        assert not evaluate(client, live.grant("su-late")).allowed
        assert len(seen) == 1
