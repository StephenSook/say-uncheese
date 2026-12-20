"""Drive the browser fixture in process, with real sessions and no listening socket."""

import json
import re
from itertools import islice
from pathlib import Path

import pytest

from services.api.events import EVENT_NAMES
from services.api.images import validate_png
from tests.api.test_app import call, workshop
from tests.api.test_images import PNG
from tests.web.scripted_api import make_app


@pytest.fixture(scope="module")
def completed():
    app = make_app(delay=0.001)
    base, auth = workshop(app)
    other, other_auth = workshop(app)
    call(app, "POST", base + "/grant", 409, auth=auth)
    call(app, "POST", base + "/picture", auth=auth, CONTENT_TYPE="image/png", body=PNG)
    call(app, "POST", base + "/grant", auth=auth)
    _, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    events = [json.loads(line) for line in stream]
    helpers = ["helper-1", "helper-2", "helper-3"]
    assert events[0]["name"] == "workshop.ready"
    assert events[0]["data"] == {"helpers": helpers}
    assert [e["name"] for e in events[1:]] == ["card.queued"] * 3 + ["access.requested"] * 3
    requests = []
    for i, helper in enumerate(helpers, 1):
        queued = events[i]["data"]
        assert queued == {
            "card": f"c{i}",
            "helper": helper,
            "template": ("globe-v1", "foil-v1", "post-v1")[i - 1],
            "picture": True,
        }
        draft = events[i + 3]["data"]
        assert set(draft) == {"request", "helper", "method", "host", "path", "binary"}
        assert draft["helper"] == helper and draft["method"] == "GET"
        assert all(isinstance(v, str) and v for v in draft.values())
        requests.append(draft["request"])
    assert len(set(requests)) == len(helpers)
    call(app, "POST", base + "/takeback", 409, auth=auth)
    expected = []
    for i, request in enumerate(requests, 1):
        body = json.dumps({"request": request}).encode()
        call(app, "POST", base + "/approve", 403, auth=other_auth, body=body)
        for _ in range(2):
            _, approved = call(app, "POST", base + "/approve", auth=auth, body=body)
            assert approved == {"approved": True}
        helper = helpers[i - 1]
        fields = {"card": f"c{i}", "helper": helper}
        expected.append(("grant.loaded", {"request": request, "helper": helper}))
        expected.append(("card.fetching", fields))
        if i != 2:
            expected.append(("card.made", fields))
        if i == 1:
            expected.append(("card.released", {"card": "c1", "recipient": "mock-recipient"}))
    _, stream = call(app, "GET", base + f"/events?after={len(events)}&wait=0", auth=auth)
    made = [json.loads(line) for line in stream]
    assert [(e["name"], e["data"]) for e in made] == expected
    events.extend(made)
    call(app, "GET", base + "/cards/c1", 403, auth=other_auth)
    call(app, "GET", other + "/cards/c1", 404, auth=other_auth)
    call(app, "GET", base + "/cards/c2", 404, auth=auth)
    assert call(app, "GET", base + "/receipt", auth=auth)[1]["state"] == "ready"
    _, result = call(app, "POST", base + "/takeback", auth=auth)
    expected = [
        ("card.failed", {"card": "c2", "helper": "helper-2"}),
        ("takeback.committed", {"revision": 2}),
    ]
    expected.extend(("policy.loaded", {"helper": h}) for h in helpers)
    for helper in helpers:
        download = "download.cut" if helper == "helper-2" else "download.none_open"
        for name in (download, "fetch.denied", "regrant.refused"):
            expected.append((name, {"helper": helper}))
        if helper == "helper-1":
            expected.append(("card.none_unsent", {"helper": helper}))
    expected.extend(
        [
            ("card.rebuilt", {"card": "c4", "replaces": "c2"}),
            ("card.not_rebuilt", {"card": "c5", "replaces": "c3", "reason": "failed"}),
            ("receipt.ready", {"status": "complete"}),
        ]
    )
    _, stream = call(app, "GET", base + f"/events?after={len(events)}&wait=2", auth=auth)
    taken = [json.loads(line) for line in islice(stream, len(expected))]
    stream.close()
    events.extend(taken)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert not list(call(app, "GET", other + "/events?wait=0", auth=other_auth)[1])
    for card in ("c1", "c4"):
        _, data = call(app, "GET", base + "/cards/" + card, auth=auth)
        assert validate_png(data) == data
    call(app, "GET", base + "/cards/c5", 404, auth=auth)
    return dict(events=events, result=result, receipt=receipt, taken=taken, expected=expected)


def test_scripted_workshop(completed):
    assert [(e["name"], e["data"]) for e in completed["taken"]] == completed["expected"]
    assert completed["result"] == {"status": "complete", "revision": 2}
    assert completed["receipt"]["takeback"] == "complete"


def test_scripted_event_fields(completed):
    events = completed["events"]
    docs = (Path(__file__).resolve().parents[2] / "docs/API.md").read_text()
    fields = {
        name: {field.split(":")[0].strip() for field in data.split(",")}
        for name, data in re.findall(r"\| `([\w.]+)` \| `\{([^}]+)\}` \|", docs)
    }
    assert fields.keys() == EVENT_NAMES
    assert fields["card.not_rebuilt"] == {"card", "replaces", "reason"}
    assert {"card.rebuilt", "card.not_rebuilt"} <= {e["name"] for e in events}
    for event in events:
        assert set(event) == {"seq", "time", "name", "data"}
        assert set(event["data"]) == fields[event["name"]]


def test_scripted_ledger(completed):
    receipt = completed["receipt"]
    assert receipt["K"] + receipt["F"] + receipt["pending"] + receipt["unverified"] == receipt["N"]
    assert receipt["D"] == receipt["U"] == receipt["U_changed"] == receipt["U_unknown"] == 0
    assert receipt["N"] == len(receipt["rows"]) == 2
    assert receipt["K"] == receipt["F"] == receipt["failed"] == receipt["S"] == 1
    assert receipt["S_rows"] == [{"version_id": 1, "sent_revision": 1}]
    assert [
        (r["old_version_id"], r["replacement_version_id"], r["status"]) for r in receipt["rows"]
    ] == [(2, 4, "passed"), (3, 5, "failed")]
    assert [c["state"] for c in receipt["cards"]] == [
        "sent",
        "rebuilt",
        "not_rebuilt",
        "rebuilt",
        "not_rebuilt",
    ]


def test_unanswered_drafts_expire_without_fetching():
    app = make_app(approval_timeout=0)
    base, auth = workshop(app)
    call(app, "POST", base + "/picture", auth=auth, CONTENT_TYPE="image/png", body=PNG)
    call(app, "POST", base + "/grant", auth=auth)
    _, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    events = [json.loads(line) for line in stream]
    request = next(e["data"]["request"] for e in events if e["name"] == "access.requested")
    body = json.dumps({"request": request}).encode()
    call(app, "POST", base + "/approve", 404, auth=auth, body=body)
    assert call(app, "GET", base + "/receipt", auth=auth)[1]["state"] == "ready"
    _, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    assert all(json.loads(line)["name"] != "card.fetching" for line in stream)
