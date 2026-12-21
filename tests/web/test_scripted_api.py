"""Drive the browser fixture in process, with real sessions and no listening socket."""

import json
import re
from hashlib import sha256
from io import BytesIO
from itertools import islice
from pathlib import Path

import pytest
from PIL import Image

from services.api.events import EVENT_NAMES
from services.renderer_py.render import render_run
from tests.api.test_app import call, workshop
from tests.api.test_images import PNG
from tests.web.scripted_api import CARDS, OPEN, PLAIN, make_app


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
    helpers = list(CARDS)
    assert events[0]["name"] == "workshop.ready"
    assert events[0]["data"] == {"helpers": helpers}
    assert [e["name"] for e in events[1:]] == ["card.queued"] * 8 + ["access.requested"] * 3
    queued = [e["data"] for e in events[1:9]]
    assert [q["card"] for q in queued] == [f"c{i}" for i in range(1, 9)]
    assert [q["helper"] for q in queued if q["picture"]] == [h for h in helpers for _ in range(2)]
    plain = {q["card"]: (q["helper"], q["template"]) for q in queued if not q["picture"]}
    assert plain == PLAIN == {"c7": ("helper-1", "envelope-v1"), "c8": ("helper-2", "tag-v1")}
    requests = []
    for helper, event in zip(helpers, events[9:], strict=True):
        draft = event["data"]
        assert set(draft) == {"request", "helper", "method", "host", "path", "binary"}
        assert draft["helper"] == helper and draft["method"] == "GET"
        assert all(isinstance(v, str) and v for v in draft.values())
        requests.append(draft["request"])
    assert len(set(requests)) == len(helpers)
    expected = []
    for helper, request in zip(helpers, requests, strict=True):
        body = json.dumps({"request": request}).encode()
        call(app, "POST", base + "/approve", 403, auth=other_auth, body=body)
        for _ in range(2):
            _, approved = call(app, "POST", base + "/approve", auth=auth, body=body)
            assert approved == {"approved": True}
        expected.append(("grant.loaded", {"request": request, "helper": helper}))
        for card in CARDS[helper]:
            fields = {"card": card, "helper": helper}
            if card != OPEN:
                expected.extend([("card.fetching", fields), ("card.made", fields)])
            if card == "c1":
                expected.append(("card.released", {"card": "c1", "recipient": "mock-recipient"}))
    _, stream = call(app, "GET", base + f"/events?after={len(events)}&wait=0", auth=auth)
    made = [json.loads(line) for line in stream]
    assert [(e["name"], e["data"]) for e in made] == expected
    events.extend(made)
    call(app, "GET", base + "/cards/c1", 403, auth=other_auth)
    call(app, "GET", other + "/cards/c1", 404, auth=other_auth)
    call(app, "GET", base + "/cards/c2", 404, auth=auth)
    # One download is still open, so the workshop is not ready yet.
    assert call(app, "GET", base + "/receipt", auth=auth)[1]["state"] == "granting"
    _, result = call(app, "POST", base + "/takeback", auth=auth)
    expected = [("card.failed", {"card": OPEN, "helper": "helper-2"})]
    expected.append(("takeback.committed", {"revision": 2}))
    expected.extend(("policy.loaded", {"helper": h}) for h in helpers)
    for helper in helpers:
        download = "download.cut" if helper == "helper-2" else "download.none_open"
        for name in (download, "fetch.denied", "regrant.refused"):
            expected.append((name, {"helper": helper}))
    for new, old in enumerate(("c2", "c3", "c4", "c5"), 9):
        expected.append(("card.rebuilt", {"card": f"c{new}", "replaces": old}))
    expected.append(("card.not_rebuilt", {"card": "c13", "replaces": "c6", "reason": "failed"}))
    expected.append(("receipt.ready", {"status": "complete"}))
    _, stream = call(app, "GET", base + f"/events?after={len(events)}&wait=2", auth=auth)
    taken = [json.loads(line) for line in islice(stream, len(expected))]
    stream.close()
    events.extend(taken)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert not list(call(app, "GET", other + "/events?wait=0", auth=other_auth)[1])
    # The sent card holds the picture. Each rebuilt card is the same card without it.
    clean, sent = render_run(), render_run(PNG)
    real = dict(c1=sent["globe"], c7=clean["envelope"], c8=clean["tag"])
    vectors = json.loads(Path("crates/card-core/tests/vectors/cases.json").read_text())
    bundled = {v["name"]: v for v in vectors if v["name"].startswith("bundle-")}
    replacements = dict(c9="foil", c10="foil", c11="post", c12="post")
    assert receipt["clean_recipes"].keys() == replacements.keys()
    for card, name in replacements.items():
        vector = bundled[f"bundle-{name}-v1"]
        assert receipt["clean_recipes"][card] == vector["recipe"]
        _, data = call(app, "GET", base + "/cards/" + card, auth=auth)
        with Image.open(BytesIO(data)) as image:
            assert sha256(image.tobytes()).hexdigest() == vector["sha256"]
    assert sent["globe"] != clean["globe"]
    for card, expected_png in real.items():
        _, data = call(app, "GET", base + "/cards/" + card, auth=auth)
        assert data == expected_png, card
    for card in ("c2", OPEN, "c13"):
        call(app, "GET", base + "/cards/" + card, 404, auth=auth)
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
    assert receipt["D"] == receipt["U_changed"] == receipt["U_unknown"] == 0
    assert receipt["N"] == len(receipt["rows"]) == 5
    assert receipt["K"] == 4 and receipt["U"] == 2
    assert receipt["F"] == receipt["failed"] == receipt["S"] == 1
    assert receipt["S_rows"] == [{"version_id": 1, "sent_revision": 1}]
    assert [
        (r["old_version_id"], r["replacement_version_id"], r["status"]) for r in receipt["rows"]
    ] == [
        (2, 9, "passed"),
        (3, 10, "passed"),
        (4, 11, "passed"),
        (5, 12, "passed"),
        (6, 13, "failed"),
    ]
    states = {c["card"]: c["state"] for c in receipt["cards"]}
    assert len(states) == len(receipt["cards"]) == 13
    assert states.pop("c1") == "already_sent"
    assert states.pop(OPEN) == "failed"
    assert states.pop("c7") == states.pop("c8") == "unchanged"
    assert states.pop("c6") == states.pop("c13") == "not_rebuilt"
    assert set(states.values()) == {"rebuilt"}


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
