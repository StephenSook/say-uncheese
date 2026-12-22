"""Offline controls for the live tests. Nothing here starts a gateway."""

import json
from contextlib import closing
from unittest.mock import Mock, patch

import grpc
import pytest

from services.guard import guard, ledger_adapter
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger
from tests.guard.conftest import Context, MemoryChannel
from tests.guard.test_guard import evaluate
from tests.live import gateway_fixture as live


def test_host_control_checks_the_same_get_and_picture():
    from tests.live import test_deny_rule as deny

    report = {"sandbox": 403}
    with patch("http.client.HTTPConnection") as connection:
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = deny.check.PICTURE
        deny.host_control(report, 8765)
        connection.assert_called_once_with("127.0.0.1", 8765, timeout=6)
        conn.request.assert_called_once_with(
            "GET", deny.PATH, headers={"Host": f"{deny.check.HOST}:8765"}
        )
        assert report == {"sandbox": 403, "host": 200}
        response.status = 403
        with pytest.raises(AssertionError):
            deny.host_control(report, 8765)
        assert report["host"] == 403
        response.status = 200
        response.read.return_value = b"wrong origin"
        with pytest.raises(AssertionError):
            deny.host_control(report, 8765)
        conn.request.side_effect = TimeoutError("private")
        with pytest.raises(TimeoutError):
            deny.host_control(report, 8765)
        assert report["host"] == {"error": "TimeoutError"}


def test_main_process_stat_uses_field_22_after_the_command():
    from tests.live import test_stock_vs_guard as comparison

    prefix = "1 (a name ) here) S " + " ".join(map(str, range(4, 22)))
    assert comparison.main_identity(prefix + " 8675309 23\n") == (1, 8675309)
    for bad in (prefix, prefix + " junk", prefix + " 0", "2" + prefix[1:] + " 123"):
        with pytest.raises(ValueError):
            comparison.main_identity(bad)


def test_policy_hash_orders_maps_and_keeps_non_network_fields():
    from tests.live import test_stock_vs_guard as comparison

    a, b = sb.SandboxPolicy(version=1), sb.SandboxPolicy(version=1)
    for policy, names in ((a, ("a", "b")), (b, ("b", "a"))):
        for name in names:
            policy.network_policies[name].name = name
    assert comparison.policy_hash(a) == comparison.policy_hash(b)
    b.process.run_as_user = "1000"
    assert comparison.policy_hash(a) != comparison.policy_hash(b)


@pytest.mark.parametrize("fault", [None, "restart", "unchanged", "drift"])
def test_take_back_control_requires_same_process_and_restored_policy(fault):
    from tests.live import test_stock_vs_guard as comparison

    client = Mock()
    client.write.return_value = grpc.StatusCode.OK
    base = sb.SandboxPolicy(version=1)
    granted = sb.SandboxPolicy(version=1)
    picture = live.grant("su-compare").merge_operations[0].add_rule.rule
    granted.network_policies["picture"].CopyFrom(picture)
    policies = [
        base,
        base if fault == "unchanged" else granted,
        sb.SandboxPolicy(version=2) if fault == "drift" else base,
    ]
    client.read.side_effect = [Mock(policy=p) for p in [*policies, granted]]
    ticks = [77, 77, 78 if fault == "restart" else 77]
    client.gw.exec.side_effect = [
        Mock(returncode=0, stdout="1 (main) S " + "0 " * 18 + str(t)) for t in ticks
    ]
    if fault:
        with pytest.raises(AssertionError):
            comparison.run(client, "stock")
        client.write.assert_not_called()
    else:
        assert comparison.run(client, "stock") == grpc.StatusCode.OK
    rows = [c.kwargs for c in client.record.call_args_list if c.args == ("snapshot",)]
    assert [row["phase"] for row in rows] == ["before_grant", "after_grant", "after_take_back"]
    assert [(row["pid"], row["start_ticks"]) for row in rows] == [(1, t) for t in ticks]
    assert [row["policy_sha256"] for row in rows] == [comparison.policy_hash(p) for p in policies]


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
