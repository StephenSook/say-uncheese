"""Exercise the API in process with the real local model and guarded gateway."""

import json
import os
import shutil
import time
from collections import Counter

import pytest

from services.api.__main__ import build_app, shutdown
from services.workshop.live import LiveEnvironment
from tests.api.test_app import call, workshop
from tests.api.test_images import PNG

pytestmark = pytest.mark.live


def run_workshop(app, *, timeout=1500):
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
    result = post("/takeback")
    receipt = get("/receipt")
    if result.get("status") != "complete":
        tail = [json.loads(line) for line in get("/events?wait=0")][before:]
        keep()
        pytest.fail(json.dumps({"takeback": result, "receipt": receipt, "events": tail}, indent=1))
    assert receipt["state"] == "done" and receipt["takeback"] == "complete"
    assert receipt["K"] + receipt["F"] + receipt["pending"] + receipt["unverified"] == receipt["N"]
    assert receipt["D"] == 0
    assert receipt["S"] == 1 and receipt["N"] == sum(made.values()) - 1
    assert receipt["K"] == receipt["N"]
    events = [json.loads(line) for line in get("/events?wait=0")]
    assert events[-1]["name"] == "receipt.ready"
    for helper in sorted(helpers):
        names = {e["name"] for e in events if e["data"].get("helper") == helper}
        assert names & {"download.cut", "download.none_open"}, helper
        assert "regrant.refused" in names, helper
        assert "fetch.denied" in names, helper
    return room.env


def test_live_workshop():
    if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        pytest.skip("Set SAY_UNCHEESE_LIVE=1 on the configured workshop worker.")
    app = build_app()
    try:
        env = run_workshop(app)
        assert isinstance(env, LiveEnvironment)
    finally:
        shutdown(app)
    assert app.service.numbers()["workshops_open"] == 0
    assert env.server is None and not env.thread.is_alive()
    assert not env.intake.root.exists()
    assert env.gateway.proc is None and env.gateway._guard is None
    assert env.gateway.state is None and not env.gateway.sandboxes
    assert not env.gateway.leftover_containers()
