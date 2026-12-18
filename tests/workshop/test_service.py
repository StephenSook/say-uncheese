"""Run workshops with real files and no gateway."""

import json
import re
import secrets
from collections import Counter
from contextlib import closing
from hashlib import sha256

import pytest

from services.api.app import ApiApp
from services.api.service import Busy, UnknownCard, UnknownRequest, WrongState
from services.api.session import Sessions
from services.broker.helpers import Decision
from services.ledger import Ledger
from services.picture.server import PictureApp
from services.renderer_py.render import CARDS, TEMPLATES
from tests.api.test_app import ORIGIN, call, workshop
from tests.api.test_images import PNG
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_contract import FIELDS

HELPERS = ["helper-1", "helper-2", "helper-3"]
DIGEST = sha256(PNG).hexdigest()
PLAIN = {template: b"plain" for template in TEMPLATES if template not in CARDS}


@pytest.fixture
def env():
    events = [
        {"event": "takeback.committed"},
        {"event": "origin.closed_to_new_requests"},
        {"event": "policy.loaded", "helper": HELPERS[0]},
        {"event": "download.none_open", "helper": HELPERS[0]},
        {"event": "fetch.denied", "helper": HELPERS[0]},
        {"event": "regrant.refused", "helper": HELPERS[0]},
        {"event": "card.rebuilt", "helper": HELPERS[0]},
        {"event": "receipt.ready"},
    ]
    return RecordingEnvironment(HELPERS, b"picture-card", PLAIN, b"clean", events)


@pytest.fixture
def service(tmp_path, env):
    from services.workshop.config import Config
    from services.workshop.service import Workshops

    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", approval_timeout=3)
    instance = Workshops(config, env.factory)
    yield instance
    instance.close()


def start(service, wid):
    service.create(wid, None)
    service.put_picture(wid, PNG)
    service.grant(wid)


def drafts(log):
    found = []
    for line in log.stream(0, 3):
        row = json.loads(line)
        if row["name"] == "access.requested":
            found.append(row["data"]["request"])
            if len(found) == len(HELPERS):
                return found
    pytest.fail("Missing helper requests")


def test_full_workshop(service, env, tmp_path):
    app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
    base, auth = workshop(app, sender_name="  snow  ")
    wid = base.split("/")[-1]

    def post(step, status=200, **fields):
        return call(app, "POST", base + step, status, auth=auth, body=json.dumps(fields).encode())[
            1
        ]

    _, picture = call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    origin = picture["asset_id"]
    assert re.fullmatch("[A-Za-z0-9_-]{32}", origin)
    assert PictureApp(tmp_path)._path(origin).read_bytes() == PNG
    post("/grant")
    requests = drafts(service.events(wid))
    assert not env.decisions
    post("/takeback", 409)
    assert post("/approve", 404, request="unknown1")["error"] == "request"
    for request in requests:
        assert post("/approve", request=request) == {"approved": True}
        post("/approve", 404, request=request)
    service.wait_for_jobs(wid, 3)
    assert env.decisions == dict.fromkeys(HELPERS, Decision(True, "person:visitor:" + wid))
    jobs = [c for c in env.calls if c[0] == "make"]
    assert Counter(c[1].helper for c in jobs) == dict.fromkeys(HELPERS, 2)
    assert {c[1].template for c in jobs} == set(CARDS)
    assert len({c[2] for c in jobs}) == len(HELPERS)
    with closing(Ledger(env.path)) as ledger:
        [sent] = ledger.sent_versions(DIGEST)
        unsent = ledger.pending()
    assert len(unsent) == 5
    assert service.card(wid, f"c{sent}") == env.picture
    for job in unsent:
        with pytest.raises(UnknownCard):
            service.card(wid, f"c{job.version}")
    assert service.numbers() == {"workshops_open": 1, "cards_made": 6, "takebacks_completed": 0}
    post("/takeback")
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert receipt["sender_name"] == "  snow  "
    assert receipt["takeback"] == "complete"
    assert receipt["state"] == "done"
    assert receipt["K"] == receipt["N"] == len(unsent)
    assert receipt["S"] == 1 and receipt["D"] == 0
    assert ("take_back", DIGEST, origin, HELPERS) in env.calls
    assert service.numbers()["takebacks_completed"] == 1
    assert service.card(wid, f"c{sent}") == env.picture
    for row in receipt["rows"]:
        assert service.card(wid, f"c{row['replacement_version_id']}") == env.replacement
        call(app, "GET", base + f"/cards/c{row['old_version_id']}", 404, auth=auth)
    _, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    events = []
    for line in stream:
        for private in (DIGEST, auth.split()[1], "snow"):
            if private.encode() in line:
                pytest.fail("Private field in event")
        row = json.loads(line)
        assert set(row["data"]) == set(FIELDS[row["name"]].split())
        events.append(row)
    names = [row["name"] for row in events]
    assert names.count("card.made") == names.count("card.fetching") == 6
    assert names.count("grant.loaded") == 3
    assert names.count("card.queued") == 8
    assert names.count("card.rebuilt") == 5
    assert names.count("receipt.ready") == 1
    assert names[0] == "workshop.ready" and names[-1] == "receipt.ready"
    assert "download.cut" not in names and "download.none_open" in names
    queued = {row["data"]["card"]: row["data"] for row in events if row["name"] == "card.queued"}
    made = [row["data"]["card"] for row in events if row["name"] == "card.made"]
    assert made[0] == f"c{sent}"
    releases = [e["data"] for e in events if e["name"] == "card.released"]
    assert releases == [{"card": made[0], "recipient": "mock-recipient"}]
    for card, data in queued.items():
        if not data["picture"]:
            assert service.card(wid, card) == PLAIN[data["template"]]


def test_state_guards(service):
    service.create("one", None)
    with pytest.raises(Busy):
        service.create("two", None)
    with pytest.raises(WrongState):
        service.grant("one")
    with pytest.raises(WrongState):
        service.approve("one", "unknown1")
    service.put_picture("one", PNG)
    with pytest.raises(WrongState):
        service.put_picture("one", PNG)
    with pytest.raises(WrongState):
        service.take_back("one")
    assert service.numbers() == {"workshops_open": 1, "cards_made": 0, "takebacks_completed": 0}


def test_boot_failure(service, env):
    env.boot_error = OSError("boot failed")
    start(service, "one")
    service.wait_for_jobs("one", 3)
    assert service.receipt("one")["state"] == "failed"
    assert list(service.events("one").stream(0, 0)) == []
    assert not service.numbers()["cards_made"]


def test_expire_on_token_deadline(service, env):
    now = [10.0]
    app = ApiApp(service, Sessions(secrets.token_bytes(32), 4, lambda: now[0]), ORIGIN)
    base, auth = workshop(app)
    now[0] += 4
    call(app, "GET", base + "/receipt", 401, auth=auth)
    assert service.status()["workshops_open"] == 0
    assert env.calls.count(("teardown",)) == 1
    workshop(app)
    assert env.calls.count(("teardown",)) == 1


def test_timeout(tmp_path, env):
    from services.workshop.config import Config
    from services.workshop.service import Workshops

    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", approval_timeout=0.02)
    with closing(Workshops(config, env.factory)) as service:
        start(service, "one")
        service.wait_for_jobs("one", 3)
        assert env.decisions == dict.fromkeys(HELPERS, Decision(False, "timeout:one"))
        with pytest.raises(UnknownRequest):
            service.approve("one", "draft-helper-1")
        assert not service.numbers()["cards_made"]
        assert all(b"grant.loaded" not in line for line in service.events("one").stream(0, 0))


def test_expiry_does_not_block_other_workshops(tmp_path, env):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from threading import Event

    from services.workshop.config import Config
    from services.workshop.service import Workshops

    other = replace(env, calls=[], stopped=Event())
    began, finish = Event(), Event()

    def teardown():
        began.set()
        assert finish.wait(3)
        return {}

    env.teardown = teardown
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    factory = {"one": env.factory, "two": other.factory}
    with closing(Workshops(config, lambda wid, path: factory[wid](wid, path))) as service:
        remaining = 5
        service.create("one", None, remaining=lambda: remaining)
        service.create("two", None)
        remaining = 0
        with ThreadPoolExecutor(2) as pool:
            cleanup = pool.submit(service.status)
            try:
                assert began.wait(1)
                live = pool.submit(service.receipt, "two")
                assert live.result(timeout=1)["state"] == "new"
            finally:
                finish.set()
            assert cleanup.result()["workshops_open"] == 1
