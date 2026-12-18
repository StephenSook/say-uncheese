from contextlib import closing

from services.guard import ledger_adapter as ledger
from services.guard.gen import openshell_pb2 as api
from services.ledger import Ledger

from .test_guard import BLOCK, evaluate, network, refused, update


def test_malformed_withdrawal_names_row_and_repair(client, state):
    key = ledger.change(state, "withdraw", "test", rule=BLOCK)["id"]
    with closing(Ledger(state)) as owner:
        owner.db.execute("UPDATE withdrawn_rules SET binary='bad-path'")
    reply = evaluate(client, update(network()))
    refused(reply, "UpdateConfig", "rule.binary")
    assert key in reply.reason and "row 1" in reply.reason
    assert "absolute" in reply.reason and "bad-path" not in reply.reason
    op = api.UpdateConfigRequest(sandbox="helper")
    op.merge_operations.add().remove_rule.rule_name = "album"
    assert evaluate(client, op).allowed
    assert evaluate(client, api.UndoDraftChunkRequest(chunk_id="a")).allowed


def test_bad_rule_in_owner_history_has_repair_message(client, state):
    import json

    event = ledger.change(state, "withdraw", "test", rule=BLOCK)
    event["rule"]["method"] = "old-method"
    with closing(Ledger(state)) as owner:
        owner.db.execute("UPDATE guard_history SET event=?", (json.dumps(event),))
    reply = evaluate(client, update(network()))
    refused(reply, "UpdateConfig", "guard_history row 1")
    assert event["id"] in reply.reason and "rule.method must be GET" in reply.reason
    assert evaluate(client, api.UndoDraftChunkRequest(chunk_id="a")).allowed
