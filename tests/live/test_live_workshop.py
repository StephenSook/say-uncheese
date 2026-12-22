"""Exercise the API in process with the real local model and guarded gateway."""

import json
import os
import shutil
import time
from collections import Counter

import pytest

from services.api.__main__ import build_app, shutdown
from services.broker.rebuild import verified_replacement
from services.broker.takeback import current_facts
from services.evidence.collector import HTTP, NETWORK
from services.workshop.live import LiveEnvironment
from tests.api.test_app import call, workshop
from tests.api.test_images import PNG
from tests.live.gateway_fixture import evidence
from tests.live.workshop_origin import workshop_origin

pytestmark = pytest.mark.live


def local_chats(log):
    # Keep the proxy's request metadata. It never records prompts or headers.
    chats = [
        row
        for row in map(json.loads, log.read_text().splitlines())
        if row["method"] == "POST" and row["path"] == "/api/chat"
    ]
    assert any(row["verdict"] == "pass" and row["body_bytes"] for row in chats)
    return chats


def check_refusals(rows, helper, sandbox, host, path, revision):
    # API events omit the decisions. Read the broker's proof after the last policy load.
    facts = {r["event"]: r["evidence"] for r in current_facts(rows, [helper])}
    assert {"fetch.denied", "regrant.refused"} <= facts.keys(), helper
    fetch, grant = facts["fetch.denied"], facts["regrant.refused"]
    assert fetch["helper_id"] == helper and fetch["path"] == path
    assert fetch["host"] == grant["host"] == host and grant["sandbox"] == sandbox
    deny = fetch.get("deny", {})
    assert deny.get("event") == "deny" and deny["origin"] == "sandbox"
    assert deny["layer"] in (HTTP, NETWORK) and deny["host"] == host and deny["port"] == 443
    if deny["layer"] == HTTP:
        assert deny["method"] == "GET" and deny["path"] == path
    assert deny["time_ms"] > fetch["load"]["time_ms"]
    assert fetch["before"]["requests"] == fetch["after"]["requests"]

    guard, gateway = grant["guard"], grant["gateway"]
    assert guard["layer"] == "guard" and guard["event"] == guard["decision"] == "deny"
    assert guard["binding_id"] == "validate-UpdateConfig" and guard["joined"] is True
    assert guard["matched_rule_id"] == f"p-{revision}"
    assert guard["method"] == gateway["operation"] == "UpdateConfig"
    assert guard["request_id"] and guard["request_id"] == gateway["request_id"]
    assert guard["gateway_ocsf_source"] == gateway["source"]
    assert gateway["status_detail"] == "rejected:permission_denied"
    return dict(
        helper=helper,
        layer=deny["layer"],
        load_ms=fetch["load"]["time_ms"],
        deny_ms=deny["time_ms"],
        rule=guard["matched_rule_id"],
        decision=guard["decision_id"],
        request=gateway["request_id"],
        status=gateway["status_detail"],
    )


def check_rebuilds(receipt):
    rows = receipt["rows"]
    assert len(rows) == receipt["N"] > 0
    assert len({row["replacement_version_id"] for row in rows}) == len(rows)
    for row in rows:
        assert row["status"] == "passed" and row["release_check"] is True, row


def run_workshop(app, *, timeout=1500, record=None):
    base, auth = workshop(app)
    room = app.service._room(base.split("/")[-1])

    def get(step):
        return call(app, "GET", base + step, auth=auth)[1]

    def post(step, **fields):
        return call(app, "POST", base + step, auth=auth, body=json.dumps(fields).encode())[1]

    def keep():
        # Teardown deletes a failed run's evidence; keep a copy for diagnosis.
        if diag := os.environ.get("SAY_UNCHEESE_LIVE_DIAG"):
            shutil.copytree(app.service.config.evidence_root, diag, dirs_exist_ok=True)

    call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    post("/grant")
    deadline = time.monotonic() + timeout
    cursor = 0
    approved = set()
    while time.monotonic() < deadline:
        for line in get(f"/events?after={cursor}&wait=1"):
            event = json.loads(line)
            assert event["seq"] == cursor + 1
            cursor = event["seq"]
            if event["name"] == "access.requested":
                data = event["data"]
                assert post("/approve", request=data["request"]) == {"approved": True}
                approved.add(data["helper"])
        state = get("/receipt")["state"]
        if state != "granting":
            assert state == "ready"
            break
    else:
        pytest.fail("Workshop jobs did not finish before the test deadline.")

    helpers = set(room.expected)
    assert helpers and approved == helpers
    events = [json.loads(line) for line in get("/events?wait=0")]
    made = Counter(row["data"]["helper"] for row in events if row["name"] == "card.made")
    if made != dict.fromkeys(helpers, 2):
        keep()
        rows = [[e["seq"], e["name"], e["data"]] for e in events]
        pytest.fail(json.dumps({"made": made, "events": rows}))
    before = len(events)
    if record:
        record("cards.made", approved=sorted(approved), made=made)
    result = post("/takeback")
    receipt = get("/receipt")
    if record:
        record("takeback", status=result.get("status"), rows=receipt.get("rows"))
    if result.get("status") != "complete":
        tail = [json.loads(line) for line in get("/events?wait=0")][before:]
        keep()
        pytest.fail(json.dumps({"takeback": result, "receipt": receipt, "events": tail}, indent=1))
    assert receipt["state"] == "done" and receipt["takeback"] == "complete"
    assert receipt["K"] + receipt["F"] + receipt["pending"] + receipt["unverified"] == receipt["N"]
    assert receipt["D"] == 0
    assert receipt["S"] == 1 and receipt["N"] == sum(made.values()) - 1
    assert receipt["K"] == receipt["N"]
    check_rebuilds(receipt)
    events = [json.loads(line) for line in get("/events?wait=0")][before:]
    assert events[-1]["name"] == "receipt.ready"
    assert sum(e["name"] == "card.rebuilt" for e in events) == receipt["N"]
    for helper in sorted(helpers):
        names = {e["name"] for e in events if e["data"].get("helper") == helper}
        assert names & {"download.cut", "download.none_open"}, helper
        assert "regrant.refused" in names, helper
        assert "fetch.denied" in names, helper
    env = room.env
    if isinstance(env, LiveEnvironment):
        assert record is not None
        log = env.root / "takeback/events.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        for helper in sorted(helpers):
            proof = check_refusals(
                rows,
                helper,
                env.bindings[helper][0],
                env.host,
                "/p/" + room.origin_id,
                result["revision"],
            )
            record("refusals", **proof)
        for row in receipt["rows"]:
            card = f"c{row['replacement_version_id']}"
            png = get("/cards/" + card)
            recipe = receipt["clean_recipes"][card]
            assert verified_replacement(recipe, png, room.digest, use_core=True) == png
            record("card.checked", card=card)
    return room.env


def test_live_workshop(monkeypatch):
    if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        pytest.skip("Set SAY_UNCHEESE_LIVE=1 on the configured workshop worker.")
    with evidence("test_live_workshop") as record, workshop_origin(monkeypatch):
        app = build_app()
        try:
            env = run_workshop(app, record=record)
            assert isinstance(env, LiveEnvironment)
            if os.environ.get("CI") == "true":
                route = env.settings.model_route
                assert route.provider_id == "ollama" and not route.auth_env
                assert route.provider["baseUrl"] == "http://127.0.0.1:11434"
                record("ollama", model=route.model, requests=local_chats(env.proxy.record))
        finally:
            shutdown(app)
        assert app.service.numbers()["workshops_open"] == 0
        assert env.server is None and not env.thread.is_alive()
        assert not env.intake.root.exists()
        assert env.gateway.proc is None and env.gateway._guard is None
        assert env.gateway.state is None and not env.gateway.sandboxes
        assert not env.gateway.leftover_containers()
        record("teardown")
