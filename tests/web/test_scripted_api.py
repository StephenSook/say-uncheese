"""Drive the browser fixture in process, with real sessions and no listening socket."""

import json
from itertools import islice

from services.api.images import validate_png
from tests.api.test_app import call, workshop
from tests.api.test_images import PNG
from tests.web.scripted_api import make_app


def test_scripted_workshop():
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
        expected.extend([("card.fetching", fields), ("card.made", fields)])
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
    call(app, "POST", base + "/takeback", auth=auth)
    expected = [("takeback.committed", {"revision": 1})]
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
            ("card.rebuilt", {"card": "c5", "replaces": "c3"}),
            ("receipt.ready", {"status": "complete"}),
        ]
    )
    _, stream = call(app, "GET", base + f"/events?after={len(events)}&wait=2", auth=auth)
    taken = [json.loads(line) for line in islice(stream, len(expected))]
    stream.close()
    assert [(e["name"], e["data"]) for e in taken] == expected
    events.extend(taken)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert receipt["totals"] == {"rebuilt": 2, "already_sent": 1}
    assert receipt["takeback"] == "complete"
    for card in ("c1", "c4", "c5"):
        _, data = call(app, "GET", base + "/cards/" + card, auth=auth)
        assert validate_png(data) == data
    assert not list(call(app, "GET", other + "/events?wait=0", auth=other_auth)[1])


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
