"""Drive the browser fixture in process, with real sessions and no listening socket."""

import json
from itertools import islice

from services.api.images import validate_png
from services.broker.takeback import check_order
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
    _, stream = call(app, "GET", base + "/events?wait=2", auth=auth)
    grant = ["grant.loaded"] + ["card.queued", "card.fetching", "card.made", "card.released"] * 3
    events = [json.loads(line) for line in islice(stream, len(grant))]
    stream.close()
    assert [e["name"] for e in events] == grant
    released = [e["data"]["card_id"] for e in events if e["name"] == "card.released"]
    assert len(set(released)) == 3
    card = "/cards/" + released[0]
    call(app, "GET", base + card, 403, auth=other_auth)
    call(app, "GET", other + card, 404, auth=other_auth)
    call(app, "GET", base + "/receipt", 503, auth=auth)
    call(app, "POST", base + "/takeback", auth=auth)
    names = [
        "takeback.committed",
        "policy.loaded",
        "download.cut",
        "fetch.denied",
        "regrant.refused",
        "card.rebuilt",
        "card.rebuilt",
        "receipt.ready",
    ]
    _, stream = call(app, "GET", base + f"/events?after={len(grant)}&wait=2", auth=auth)
    taken = [json.loads(line) for line in islice(stream, len(names))]
    stream.close()
    assert [e["name"] for e in taken] == names
    assert [e["seq"] for e in events + taken] == list(range(1, len(grant) + len(names) + 1))
    # The broker calls the name field "event" and puts helper alongside it.
    record = [{"event": e["name"], **e["data"]} for e in taken]
    assert check_order(record, [record[1]["helper"]]) == []
    assert [e["data"]["card_id"] for e in taken if e["name"] == "card.rebuilt"] == released[:2]
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert receipt["totals"] == {"rebuilt": 2, "already_sent": 1}
    for card_id in released:
        _, data = call(app, "GET", base + "/cards/" + card_id, auth=auth)
        assert validate_png(data) == data
    assert not list(call(app, "GET", other + "/events?wait=0", auth=other_auth)[1])
