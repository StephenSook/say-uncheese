"""Run workshops with real files and no gateway."""

import errno
import json
import re
import secrets
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from dataclasses import replace
from hashlib import sha256
from threading import Event, current_thread

import pytest

from services.api.app import ApiApp
from services.api.service import Busy, UnknownCard, UnknownRequest, WrongState
from services.api.session import Sessions
from services.broker.helpers import Decision
from services.ledger import Ledger
from services.picture.server import PictureApp
from services.renderer_py.render import CARDS, TEMPLATES
from services.workshop.config import Config
from services.workshop.environment import AccessRequest, CardOutcome, PartialBoot
from services.workshop.service import Workshops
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
    return RecordingEnvironment(HELPERS, b"picture-card", PLAIN, events)


@pytest.fixture
def service(tmp_path, env):
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", approval_timeout=3)
    instance = Workshops(config, env.factory)
    yield instance
    instance.close()


def start(service, wid):
    service.create(wid, None)
    service.put_picture(wid, PNG)
    service.grant(wid)


def make_nothing(env):
    """Each helper gets a card to make and fails before it asks for the picture."""

    def fail(job, decide):
        raise OSError("not made")

    env.make_card = fail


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
        body = json.dumps(fields).encode()
        return call(app, "POST", base + step, status, auth=auth, body=body)[1]

    _, picture = call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    origin = picture["asset_id"]
    assert re.fullmatch("[A-Za-z0-9_-]{32}", origin)
    assert PictureApp(tmp_path)._path(origin).read_bytes() == PNG
    # Before the grant there is nothing to take back from; during it, take-back is allowed
    # (tests/workshop/test_midrun.py covers that path).
    post("/takeback", 409)
    post("/grant")
    requests = drafts(service.events(wid))
    assert not env.decisions
    assert post("/approve", 404, request="unknown1")["error"] == "request"
    for request in requests:
        assert post("/approve", request=request) == {"approved": True}
        if request == requests[0]:
            events = service.events(wid).stream(0, service.config.approval_timeout / 2)
            assert any(
                row["name"] == "grant.loaded" and row["data"]["request"] == request
                for row in map(json.loads, events)
            )
        assert post("/approve", request=request) == {"approved": True}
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
    assert "clean_recipes" not in service.receipt(wid)
    post("/takeback")
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert receipt["sender_name"] == "  snow  "
    assert receipt["takeback"] == "complete"
    assert receipt["state"] == "done"
    assert receipt["K"] == receipt["N"] == len(unsent)
    templates = {job.version: job.template for _, job, *_ in jobs}
    with closing(Ledger(env.path)) as ledger:
        assert receipt["clean_recipes"] == {
            f"c{row['replacement_version_id']}": json.loads(
                ledger.pinned_recipe(templates[row["old_version_id"]], DIGEST)
            )
            for row in receipt["rows"]
        }
    assert all(recipe["assets"] == {} for recipe in receipt["clean_recipes"].values())
    assert receipt["S"] == 1 and receipt["D"] == 0
    # The envelope and the tag never held the picture. The receipt counts both as unchanged.
    assert receipt["U"] == 2 and receipt["U_changed"] == receipt["U_unknown"] == 0
    assert [c for c in receipt["cards"] if "template" in c] == [
        dict(card="c7", template="envelope-v1", state="unchanged"),
        dict(card="c8", template="tag-v1", state="unchanged"),
    ]
    assert ("take_back", DIGEST, origin, HELPERS) in env.calls
    assert service.numbers()["takebacks_completed"] == 1
    assert service.card(wid, f"c{sent}") == env.picture
    for row in receipt["rows"]:
        version = row["replacement_version_id"]
        with closing(Ledger(env.path)) as ledger:
            assert sha256(service.card(wid, f"c{version}")).hexdigest() == ledger.version_digest(
                version
            )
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
    assert events[-1]["data"] == {"status": "complete"}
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


def test_a_plain_item_is_announced_only_once_it_can_be_served(service):
    # The page downloads a plain item the moment it hears of it, so it must already be there.
    service.create("one", None)
    room = service._room("one")
    servable = {}
    append = room.log.append

    def watch(name, data):
        if name == "card.queued" and not data["picture"]:
            servable[data["card"]] = data["card"] in room.released
        return append(name, data)

    room.log.append = watch
    service.put_picture("one", PNG)
    service.grant("one")
    for request in drafts(service.events("one")):
        service.approve("one", request)
    service.wait_for_jobs("one", 3)
    assert len(servable) == len(PLAIN)
    assert all(servable.values()), servable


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


def test_boot_failure_names_the_step_in_the_journal_only(service, env, caplog):
    inner = OSError(errno.EADDRINUSE, "private gateway detail")
    inner.boot_step = "listeners"
    try:
        raise PartialBoot(["helper-1"]) from inner
    except PartialBoot as exc:
        env.boot_error = exc
    start(service, "one")
    service.wait_for_jobs("one", 3)
    assert service.receipt("one")["state"] == "failed"
    assert "Workshop run failed (PartialBoot <- OSError EADDRINUSE at listeners)." in caplog.text
    assert "private gateway detail" not in caplog.text
    assert list(service.events("one").stream(0, 0)) == []


def test_journal_label_ignores_a_step_that_is_not_a_fixed_label(service, env, caplog):
    env.boot_error = ValueError("boot failed")
    env.boot_error.boot_step = "listeners; token=abc"
    start(service, "one")
    service.wait_for_jobs("one", 3)
    assert "Workshop run failed (ValueError)." in caplog.text
    assert "token" not in caplog.text and "boot failed" not in caplog.text


def test_expire_on_token_deadline(service, env):
    now = [10.0]
    app = ApiApp(service, Sessions(secrets.token_bytes(32), 4, lambda: now[0]), ORIGIN)
    base, auth = workshop(app)
    now[0] += 4
    call(app, "GET", base + "/receipt", 401, auth=auth)
    assert service.status()["workshops_open"] == 0
    wait_for_eviction(service, base.split("/")[-1])
    assert env.calls.count(("teardown",)) == 1
    workshop(app)
    assert env.calls.count(("teardown",)) == 1


def test_timeout(tmp_path, env):
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", approval_timeout=0.02)
    with closing(Workshops(config, env.factory)) as service:
        start(service, "one")
        service.wait_for_jobs("one", 3)
        assert env.decisions == dict.fromkeys(HELPERS, Decision(False, "timeout:one"))
        with pytest.raises(UnknownRequest):
            service.approve("one", drafts(service.events("one"))[0])
        assert not service.numbers()["cards_made"]
        assert all(b"grant.loaded" not in line for line in service.events("one").stream(0, 0))


def test_expiry_does_not_block_other_workshops(tmp_path, env):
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
                assert cleanup.result(timeout=1)["workshops_open"] == 1
                live = pool.submit(service.receipt, "two")
                assert live.result(timeout=1)["state"] == "new"
            finally:
                finish.set()
            assert cleanup.result()["workshops_open"] == 1


def test_foreign_draft_and_expiry_while_waiting(tmp_path, env):
    other = replace(env, calls=[], decisions={}, stopped=Event())
    factory = {"one": env.factory, "two": other.factory}
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    with closing(Workshops(config, lambda wid, path: factory[wid](wid, path))) as service:
        start(service, "one")
        start(service, "two")
        first = drafts(service.events("one"))
        second = drafts(service.events("two"))
        with pytest.raises(UnknownRequest):
            service.approve("two", first[0])
        assert set(first).isdisjoint(second)
        assert env.path != other.path
        for request in first:
            service.approve("one", request)
        service.wait_for_jobs("one", 3)
        assert service.numbers()["cards_made"] == 6
        with closing(Ledger(env.path)) as ledger:
            [sent] = ledger.sent_versions(DIGEST)
        with pytest.raises(UnknownCard):
            service.card("two", f"c{sent}")
        service.close()
        assert service.numbers()["cards_made"] == 6
    assert other.decisions == dict.fromkeys(HELPERS, Decision(False, "timeout:two"))
    assert env.calls.count(("teardown",)) == other.calls.count(("teardown",)) == 1


def test_broker_scope_and_incomplete_rebuild(service, env):
    env.events.extend(
        [
            {"event": "download.cut", "helper": HELPERS[0], "workshop": "other"},
            {"event": "policy.loaded", "helper": HELPERS[1]},
            {"event": "policy.loaded", "helper": HELPERS[2]},
            {"event": "download.cut", "helper": HELPERS[1], "unsupported": True},
            {"event": "download.cut", "helper": HELPERS[2]},
            {"event": "card.none_unsent", "helper": HELPERS[1]},
        ]
    )
    env.status = "incomplete"
    rebuild = env.rebuild

    def mismatched(asset, revision):
        results = rebuild(asset, revision)
        results[0] = replace(results[0], card_bytes=b"different")
        return results

    env.rebuild = mismatched
    start(service, "one")
    for request in drafts(service.events("one")):
        service.approve("one", request)
    service.wait_for_jobs("one", 3)
    service.take_back("one")
    receipt = service.receipt("one")
    assert receipt["takeback"] == "incomplete"
    assert service.numbers()["takebacks_completed"] == 0
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    [failed] = [e["data"] for e in events if e["name"] == "card.not_rebuilt"]
    assert failed["reason"] == "unverified"
    cards = {item["card"]: item for item in receipt["cards"]}
    assert cards[failed["card"]] == dict(
        card=failed["card"], reason="unverified", state="not_rebuilt"
    )
    # The event names the original card too, so a page can mark the card the visitor saw.
    assert cards[failed["replaces"]] == dict(
        card=failed["replaces"], reason="unverified", state="not_rebuilt"
    )
    with pytest.raises(UnknownCard):
        service.card("one", failed["card"])
    assert [e["data"] for e in events if e["name"] == "download.cut"] == [{"helper": HELPERS[2]}]
    assert "card.none_unsent" not in [e["name"] for e in events]


def test_expire_without_more_requests(service, env):
    app = ApiApp(service, Sessions(secrets.token_bytes(32), 0.1), ORIGIN)
    workshop(app)
    assert env.stopped.wait(2)
    service.close()
    assert env.calls.count(("teardown",)) == 1


def wait_for_eviction(service, wid):
    with service._lock:
        assert service._lock.wait_for(lambda: wid not in service._rooms, timeout=3)


def test_teardown_failure_does_not_strand_other_rooms(tmp_path, env, caplog):
    other = replace(env, calls=[], stopped=Event())
    factory = {"one": env.factory, "two": other.factory}

    allow, attempted = Event(), Event()
    threads = []
    teardown = env.teardown

    def broken():
        threads.append(current_thread())
        attempted.set()
        if not allow.is_set():
            raise OSError("gateway detail")
        return teardown()

    env.teardown = broken
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    with closing(Workshops(config, lambda wid, path: factory[wid](wid, path))) as service:
        remaining = 10
        service.create("one", None, remaining=lambda: remaining)
        service.create("two", None)
        log = service.events("one")
        remaining = 0
        try:
            assert service.status()["workshops_open"] == 1
            assert attempted.wait(1)
            assert service.numbers()["workshops_open"] == 1
            assert service.receipt("two")["state"] == "new"
            with pytest.raises(Busy):
                service.create("three", None)
            assert not list(log.stream(0, 0))
        finally:
            allow.set()
        wait_for_eviction(service, "one")
        assert len(threads) >= 2 and len(set(threads)) == 1
        assert threads[0] is not current_thread()
        assert "cleanup failed" in caplog.text and "gateway detail" not in caplog.text
        service.create("one", None)
    assert other.stopped.is_set()


def test_origin_id_works_in_card_job(service, monkeypatch):
    from services.broker.grants import PICTURE_PATH
    from services.broker.helpers import CardJob

    service.create("one", None)
    candidates = iter(prefix + "a" * 31 for prefix in "_-A")

    def generate(size):
        assert size == 24
        return next(candidates)

    monkeypatch.setattr(secrets, "token_urlsafe", generate)
    asset = service.put_picture("one", PNG)
    job = CardJob("job-1", HELPERS[0], "agent:main:test", asset, DIGEST, CARDS[0])
    assert PICTURE_PATH.fullmatch(job.picture_path)


def ready(service, wid="one"):
    start(service, wid)
    requests = drafts(service.events(wid))
    for request in requests:
        service.approve(wid, request)
    service.wait_for_jobs(wid, 3)
    return requests


def test_expired_ready_room_refuses_take_back(service):
    ready(service)
    room = service._room("one")
    assert room.state == "ready"
    room.remaining = lambda: 0
    with pytest.raises(WrongState):
        room.take_back()
    with pytest.raises(WrongState):
        service.take_back("one")


@pytest.mark.parametrize("step", ["take_back", "rebuild"])
def test_retry_withdrawal(service, env, step):
    ready(service)
    original = getattr(env, step)

    def interrupt(*args):
        setattr(env, step, original)
        if step == "take_back":
            original(*args)  # The withdrawal already landed.
        raise OSError("interrupted")

    setattr(env, step, interrupt)
    with pytest.raises(OSError, match="interrupted"):
        service.take_back("one")
    assert service.receipt("one")["state"] == "ready"
    assert service.take_back("one")["status"] == "complete"
    assert sum(call[0] == "take_back" for call in env.calls) == 2
    assert service.receipt("one")["state"] == "done"
    lines = list(service.events("one").stream(0, 0))
    assert sum(b"takeback.committed" in line for line in lines) == 1


def test_withdraw_after_worker_failure(service, env):
    def fail(*args):
        raise OSError("interrupted")

    env.make_card = fail
    start(service, "one")
    service.wait_for_jobs("one", 3)
    assert service.receipt("one")["state"] == "failed"
    take_back = env.take_back
    env.take_back = fail
    with pytest.raises(OSError, match="interrupted"):
        service.take_back("one")
    assert service.receipt("one")["state"] == "failed"
    env.take_back = take_back
    assert service.take_back("one")["status"] == "complete"
    [call] = [call for call in env.calls if call[0] == "take_back"]
    assert call[3] == HELPERS


@pytest.mark.parametrize("missing", ["bytes", "fetch", "approval"])
def test_error_free_card_still_needs_bytes_fetch_and_approval(service, env, missing):
    make = env.make_card

    def incomplete(job, decide):
        if missing == "approval":
            return CardOutcome(env.picture, True, None, job.helper)
        outcome = make(job, decide)
        if missing == "bytes":
            return replace(outcome, card_bytes=None)
        return replace(outcome, fetched=False)

    env.make_card = incomplete
    if missing == "approval":
        start(service, "one")
        service.wait_for_jobs("one", 3)
    else:
        ready(service)
    room = service._room("one")
    assert room.approved == (set() if missing == "approval" else set(HELPERS))
    rows = [json.loads(line) for line in room.log.stream(0, 0)]
    assert {r["data"]["helper"] for r in rows if r["name"] == "card.failed"} == set(HELPERS)
    assert not any(r["name"] == "card.made" for r in rows)
    assert service.numbers()["cards_made"] == 0


def test_failed_card_is_visible_and_its_helper_continues(service, env):
    make = env.make_card

    def fail_first(job, decide):
        outcome = make(job, decide)
        if job.version == 1:
            return replace(outcome, fetched=False, card_bytes=None, error="private detail")
        return outcome

    env.make_card = fail_first
    ready(service)
    rows = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [r["data"] for r in rows if r["name"] == "card.failed"] == [
        {"card": "c1", "helper": "helper-1"}
    ]
    made = [r["data"]["card"] for r in rows if r["name"] == "card.made"]
    assert "c1" not in made and "c2" in made
    assert "private detail" not in json.dumps(rows)
    service.take_back("one")
    receipt = service.receipt("one")
    assert receipt["N"] == sum(receipt[k] for k in ("K", "F", "pending", "unverified"))
    assert any(row["old_version_id"] == 1 for row in receipt["rows"])


def test_receipt_separates_failed_original_from_clean_replacement(service, env):
    make = env.make_card

    def fail(job, decide):
        return replace(make(job, decide), card_bytes=None, error="private detail")

    env.make_card = fail
    ready(service)
    service.take_back("one")
    receipt = service.receipt("one")
    cards = {row["card"]: row["state"] for row in receipt["cards"]}
    assert receipt["rows"]
    for row in receipt["rows"]:
        assert cards[f"c{row['old_version_id']}"] == "failed"
        assert cards[f"c{row['replacement_version_id']}"] == "rebuilt"
    assert "private detail" not in json.dumps(receipt)


def test_invalid_rebuild_does_not_publish_partial_results(service, env):
    ready(service)
    rebuild = env.rebuild

    def missing(asset, revision):
        results = rebuild(asset, revision)
        env.rebuild = lambda *_: results
        return results[:-1]

    env.rebuild = missing
    with pytest.raises(ValueError, match="Missing replacement"):
        service.take_back("one")
    assert not any(b"card.rebuilt" in line for line in service.events("one").stream(0, 0))
    service.take_back("one")
    receipt = service.receipt("one")
    assert len({c["card"] for c in receipt["cards"]}) == len(receipt["cards"])


@pytest.mark.parametrize("step", ["factory", "rebuild"])
def test_environment_does_not_lock_requests(tmp_path, env, step):
    began, finish = Event(), Event()
    other = replace(env, calls=[], stopped=Event())
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)

    def block():
        began.set()
        assert finish.wait(3)

    def factory(wid, path):
        if wid == "one":
            return env.factory(wid, path)
        block()
        return other.factory(wid, path)

    rebuild = env.rebuild

    def paused(*args):
        block()
        return rebuild(*args)

    env.rebuild = paused
    with closing(Workshops(config, factory)) as service, ThreadPoolExecutor(2) as pool:
        ready(service)
        with closing(Ledger(env.path)) as ledger:
            [sent] = ledger.sent_versions(DIGEST)

        def check():
            assert service.status()["workshops_open"] == 1
            assert service.receipt("one")["state"] == (
                "ready" if step == "factory" else "taking_back"
            )
            assert service.card("one", f"c{sent}") == env.picture
            with pytest.raises(WrongState):
                service.approve("one", "unknown1")
            if step == "factory":
                for wid in ("two", "three"):
                    with pytest.raises(Busy):
                        service.create(wid, None)

        if step == "factory":
            task = pool.submit(service.create, "two", None)
        else:
            task = pool.submit(service.take_back, "one")
        try:
            assert began.wait(1)
            pool.submit(check).result(timeout=1)
        finally:
            finish.set()
        task.result()


def test_factory_failure_releases_directory_and_reservation(service, env):
    def fail(wid, path):
        assert path.is_file()
        raise OSError("factory failed")

    service.factory = fail
    with pytest.raises(OSError, match="factory failed"):
        service.create("one", None)
    assert [p.name for p in service.config.evidence_root.iterdir()] == [".worker.lock"]
    service.factory = env.factory
    service.create("one", None)
    assert service.status()["workshops_open"] == 1


def test_early_timer_rearms(service, env):
    delays = iter([0.01, 0.02, 0])
    service.create("one", None, remaining=lambda: next(delays, 0))
    assert env.stopped.wait(1)


def test_slow_worker_does_not_strand_cleanup(tmp_path, env, caplog):
    began, finish = Event(), Event()
    other = replace(env, calls=[], stopped=Event())

    def boot():
        began.set()
        assert finish.wait(4)
        return HELPERS

    env.boot = boot
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    factory = {"one": env.factory, "two": other.factory}
    with closing(Workshops(config, lambda wid, path: factory[wid](wid, path))) as service:
        remaining = 10
        service.create("one", None, remaining=lambda: remaining)
        service.create("two", None, remaining=lambda: remaining)
        service.put_picture("one", PNG)
        service.grant("one")
        assert began.wait(1)
        remaining = 0
        with ThreadPoolExecutor(1) as pool:
            try:
                assert pool.submit(service.numbers).result(timeout=1)["workshops_open"] == 0
                assert other.stopped.wait(1)
                assert "worker still running" in caplog.text
                assert not env.stopped.is_set()
                # The session is over, so the helpers' turns are ended, not waited for.
                assert env.stops and not other.stops
            finally:
                finish.set()
        assert env.stopped.wait(2)


@pytest.mark.parametrize(
    "name",
    [
        "download.not_cut",
        "fetch.not_denied",
        "fetch.could_not_check",
        "regrant.allowed",
        "regrant.could_not_check",
    ],
)
def test_negative_facts(service, env, name):
    env.events.extend(
        [
            {"event": "policy.loaded", "helper": HELPERS[1]},
            {"event": name, "helper": HELPERS[1], "evidence": {"detail": "private"}},
        ]
    )
    env.status = "incomplete"
    ready(service)
    service.take_back("one")
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [e["data"] for e in events if e["name"] == name] == [{"helper": HELPERS[1]}]


@pytest.mark.parametrize(
    "status,state",
    [
        ("complete", "done"),
        ("already_taken_back", "done"),
        ("incomplete", "ready"),
        ("superseded", "ready"),
    ],
)
def test_receipt_status(service, env, status, state):
    env.status = status
    ready(service)
    service.take_back("one")
    assert service.receipt("one")["state"] == state
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [e["data"] for e in events if e["name"] == "receipt.ready"] == [{"status": status}]


def test_invalid_status_is_private(service, env):
    env.status = "gateway detail"
    ready(service)
    with pytest.raises(ValueError):
        service.take_back("one")
    assert "takeback" not in service.receipt("one")
    assert not any(b"receipt.ready" in line for line in service.events("one").stream(0, 0))


def test_current_facts_on_page(service, env):
    helper = HELPERS[1]
    env.events.extend(
        [
            {"event": "takeback.resumed"},
            {"event": "policy.loaded", "helper": helper},
            {"event": "download.cut", "helper": helper},
            {"event": "quarantine.repushed", "helper": helper},
            {"event": "download.not_cut", "helper": helper},
            {"event": "download.not_cut", "helper": helper},
            {"event": "takeback.resumed", "asset": "other"},
            {"event": "quarantine.repushed", "helper": helper, "revision": -1},
        ]
    )
    env.status = "incomplete"
    ready(service)
    service.take_back("one")
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [
        (e["name"], e["data"])
        for e in events
        if e["name"].startswith(("download.", "fetch.", "regrant.", "policy.", "takeback."))
    ] == [
        ("takeback.committed", {"revision": 2}),
        ("policy.loaded", {"helper": helper}),
        ("download.cut", {"helper": helper}),
        # A second policy makes the earlier facts old. The page clears them here.
        ("policy.loaded", {"helper": helper}),
        ("download.not_cut", {"helper": helper}),
    ]


@pytest.mark.parametrize(
    "status", [None, "incomplete", "superseded", "complete", "already_taken_back"]
)
def test_eviction_storage(service, env, status, caplog):
    caplog.set_level("INFO", logger="services.workshop.service")
    env.picture = PNG
    ready(service)
    room = service._room("one")
    picture = service.origin._path(room.origin_id)
    assert picture.read_bytes() == PNG
    with closing(Ledger(env.path)) as ledger:
        assert ledger.db.execute("SELECT 1 FROM versions WHERE candidate=?", (PNG,)).fetchone()
    if status:
        env.status = status
        service.take_back("one")
    service.close()
    assert not picture.exists()
    if status in ("complete", "already_taken_back"):
        assert env.path.is_file()
        with closing(Ledger(env.path)) as ledger:
            assert not ledger.db.execute(
                "SELECT 1 FROM versions WHERE candidate IS NOT NULL"
            ).fetchone()
    else:
        assert not env.path.parent.exists()
        assert "Removed workshop picture and ledger" in caplog.text
        assert room.origin_id not in caplog.text
    assert not room.released


def test_cleanup_retries_file_removal_once_teardown_succeeds(service, env, monkeypatch):
    import shutil

    service.create("one", None)
    asset = service.put_picture("one", PNG)
    folder = env.path.parent
    remove = shutil.rmtree
    failed = Event()

    def interrupt(path, *args, **kwargs):
        if path == folder and not failed.is_set():
            failed.set()
            raise OSError("busy")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", interrupt)
    service.close()
    assert failed.is_set()
    wait_for_eviction(service, "one")
    assert not folder.exists()
    assert not service.origin._path(asset).exists()
    assert env.calls.count(("teardown",)) == 1


def test_repeat_approval_after_jobs(service):
    requests = ready(service)
    for request in requests:
        assert service.approve("one", request) == {"approved": True}
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert Counter(e["data"]["request"] for e in events if e["name"] == "grant.loaded") == Counter(
        requests
    )


def test_none_unsent_checks_each_helper(service, env):
    service.create("one", None)
    service.put_picture("one", PNG)
    room = service._room("one")

    def prepare():
        with closing(Ledger(room.path)) as ledger:
            sent = room.queue(ledger, HELPERS[0], CARDS[0], True)
            ledger.render(sent, lambda _: env.picture)
            ledger.collect(sent)
            room.release(ledger, sent)
            room.queue(ledger, HELPERS[1], CARDS[0], True)
        room.queued = True
        return {}

    room.prepare = prepare
    env.events.extend(
        [
            {"event": "policy.loaded", "helper": HELPERS[1]},
            {"event": "card.none_unsent", "helper": HELPERS[0]},
            {"event": "card.none_unsent", "helper": HELPERS[1]},
        ]
    )
    service.grant("one")
    service.wait_for_jobs("one", 3)
    service.take_back("one")
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [e["data"] for e in events if e["name"] == "card.none_unsent"] == [
        {"helper": HELPERS[0]}
    ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", "other.example.org"),
        ("path", "/p/other"),
        ("method", "POST"),
        ("binary", "worker"),
        ("binary", "/bin/*"),
        ("binary", "/bin/" + DIGEST),
        ("helper", HELPERS[1]),
        ("request_id", "short"),
        ("request_id", "bad id here"),
        ("request_id", "a" * 65),
        ("request_id", None),
        ("request_id", DIGEST),
        ("request_id", "replayed"),
    ],
)
def test_reject_invalid_draft(service, field, value):
    service.create("one", None)
    origin = service.put_picture("one", PNG)
    room = service._room("one")
    room.state = "granting"
    room.config = replace(room.config, approval_timeout=0.01)
    request = AccessRequest(
        "replayed",
        HELPERS[0],
        "GET",
        room.config.picture_host,
        f"/p/{origin}",
        "/bin/worker",
        "shown",
    )
    if value == "replayed":
        assert not room.decide(HELPERS[0], request).approve
    before = list(room.log.stream(0, 0))
    with pytest.raises(ValueError, match="fresh draft"):
        room.decide(HELPERS[0], replace(request, **{field: value}))
    assert not room.pending
    assert list(room.log.stream(0, 0)) == before


def test_second_job_uses_existing_approval(service):
    requests = ready(service)
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert len(requests) == len(HELPERS)
    for helper in HELPERS:
        names = [e["name"] for e in events if e["data"].get("helper") == helper]
        assert names.count("access.requested") == names.count("grant.loaded") == 1
        assert names.count("card.made") == 2


def test_concurrent_grants_and_eviction(service, env):
    remaining = 10
    service.create("one", None, remaining=lambda: remaining)
    service.put_picture("one", PNG)
    began, finish = Event(), Event()

    def boot():
        began.set()
        assert finish.wait(4)
        return HELPERS

    env.boot = boot
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(service.grant, "one") for _ in range(2)]
        try:
            assert began.wait(1)
            errors = [call.exception(timeout=1) for call in calls]
            assert errors.count(None) == 1
            assert sum(isinstance(error, WrongState) for error in errors) == 1
            assert service.receipt("one")["state"] == "granting"
            remaining = 0
            assert service.status()["workshops_open"] == 0
            assert not env.stopped.wait(0.2)
            assert env.path.exists()
        finally:
            finish.set()
    wait_for_eviction(service, "one")
    assert env.calls.count(("teardown",)) == 1
    assert not env.path.parent.exists()


def test_concurrent_take_back_approval_and_eviction(service, env):
    requests = ready(service)
    room = service._room("one")
    began, finish = Event(), Event()
    take_back = env.take_back

    def paused(*args):
        began.set()
        assert finish.wait(4)
        return take_back(*args)

    env.take_back = paused
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(service.take_back, "one")
        try:
            assert began.wait(1)
            with pytest.raises(WrongState):
                pool.submit(service.take_back, "one").result(timeout=1)
            with pytest.raises(WrongState):
                service.approve("one", "unknown1")
            assert service.approve("one", requests[0]) == {"approved": True}
            room.remaining = lambda: 0
            assert service.status()["workshops_open"] == 0
            assert not env.stopped.wait(0.2)
            assert env.path.exists()
        finally:
            finish.set()
        assert first.result(timeout=2)["status"] == "complete"
    wait_for_eviction(service, "one")
    assert [c[0] for c in env.calls if c[0] in ("take_back", "rebuild", "teardown")] == [
        "take_back",
        "rebuild",
        "teardown",
    ]
    assert service.numbers()["takebacks_completed"] == 1
    assert env.path.is_file()


def test_each_take_back_step_is_shown_while_the_rest_still_runs(service, env):
    steps = ("policy.loaded", "download.none_open", "fetch.denied", "regrant.refused")
    env.events[2:-1] = [dict(event=step, helper=h) for h in HELPERS for step in steps]
    ready(service)
    facts, finish = Event(), Event()
    rebuild = env.rebuild

    def slow_rebuild(*args):
        facts.set()
        assert finish.wait(4)
        return rebuild(*args)

    env.rebuild = slow_rebuild
    before = len(list(service.events("one").stream(0, 0)))

    def shown():
        rows = [json.loads(line) for line in service.events("one").stream(before, 0)]
        return [(row["name"], row["data"].get("helper")) for row in rows]

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(service.take_back, "one")
        try:
            assert facts.wait(2)
            early = shown()
            assert service.receipt("one")["state"] == "taking_back"
        finally:
            finish.set()
        assert first.result(timeout=4)["status"] == "complete"
    expected = [("takeback.committed", None)]
    expected += [(step, helper) for helper in HELPERS for step in steps]
    assert early == expected
    final = shown()
    assert final[: len(early)] == early
    # The end repeats no step. It adds the rebuilt cards and the receipt.
    assert [name for name, _ in final[len(early) :]] == ["card.rebuilt"] * 5 + ["receipt.ready"]


@pytest.mark.parametrize(
    "change",
    [
        dict(workshop="another"),
        dict(asset="another"),
        dict(helper="helper-9"),
        dict(unsupported=True),
        dict(event="picture.purged"),
    ],
)
def test_a_step_that_proves_nothing_for_this_workshop_is_not_shown(service, env, change):
    ready(service)
    take_back = env.take_back

    def extra(asset, origin, helpers, on_event):
        row = dict(
            workshop="one", asset=asset, revision=2, event="regrant.allowed", helper=HELPERS[0]
        )
        on_event(row | change)
        return take_back(asset, origin, helpers, on_event)

    env.take_back = extra
    service.take_back("one")
    lines = list(service.events("one").stream(0, 0))
    assert not any(b"regrant.allowed" in line or b"picture.purged" in line for line in lines)


def test_a_fact_that_changes_after_a_second_push_is_shown_again(service, env):
    ready(service)
    take_back = env.take_back

    def corrected(asset, origin, helpers, on_event):
        row = dict(workshop="one", asset=asset, revision=2, helper=HELPERS[0])
        on_event(row | dict(event="fetch.could_not_check"))
        return take_back(asset, origin, helpers, on_event)

    env.take_back = corrected
    service.take_back("one")
    rows = [json.loads(line) for line in service.events("one").stream(0, 0)]
    names = [r["name"] for r in rows if r["data"].get("helper") == HELPERS[0]]
    assert [n for n in names if n.startswith("fetch.")] == ["fetch.could_not_check", "fetch.denied"]


def test_a_fact_that_a_second_policy_made_old_does_not_stay(service, env):
    ready(service)
    helper = dict(helper=HELPERS[0])
    env.events[2:-1] = [
        dict(event="policy.loaded") | helper,
        dict(event="download.not_cut") | helper,
        dict(event="quarantine.repushed") | helper,
        dict(event="download.cut", unsupported=True) | helper,
    ]
    service.take_back("one")
    names = [json.loads(line)["name"] for line in service.events("one").stream(0, 0)]
    start = names.index("takeback.committed")
    assert names[start + 1 : start + 4] == ["policy.loaded", "download.not_cut", "policy.loaded"]
    assert "download.cut" not in names


def test_a_step_that_could_not_be_written_is_shown_at_the_end(service, env, monkeypatch):
    ready(service)
    env.events[2:-1] = [
        dict(event=name, helper=HELPERS[0])
        for name in ("policy.loaded", "fetch.denied", "fetch.could_not_check")
    ]
    log = service._room("one").log
    append, lost = log.append, []

    def once(name, data):
        if name == "fetch.could_not_check" and not lost:
            lost.append(name)
            raise MemoryError
        return append(name, data)

    monkeypatch.setattr(log, "append", once)
    take_back = env.take_back

    def broker(asset, origin, helpers, on_event):
        def listen(row):  # The broker goes on when its listener fails.
            with suppress(Exception):
                on_event(row)

        return take_back(asset, origin, helpers, listen)

    env.take_back = broker
    service.take_back("one")
    names = [json.loads(line)["name"] for line in service.events("one").stream(0, 0)]
    # The last look counts. The older answer is not shown a second time.
    assert lost and [n for n in names if n.startswith("fetch.")] == [
        "fetch.denied",
        "fetch.could_not_check",
    ]


def test_a_withdrawal_that_a_retry_finds_is_still_shown_once(service, env):
    ready(service)
    take_back = env.take_back
    calls = []

    def closed_early(asset, origin, helpers, on_event):
        calls.append(asset)
        if len(calls) == 1:
            with closing(Ledger(env.path)) as ledger:
                assert ledger.take_back(asset).revision == 2
            raise OSError("the origin did not answer")
        env.events[0] = dict(event="takeback.resumed")
        return take_back(asset, origin, helpers, on_event)

    env.take_back = closed_early
    with pytest.raises(OSError):
        service.take_back("one")
    service.take_back("one")
    rows = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [r["data"] for r in rows if r["name"] == "takeback.committed"] == [{"revision": 2}]


@pytest.mark.parametrize("raised", [False, True])
def test_a_partial_start_withdraws_without_its_idle_helpers(service, env, raised):
    from services.workshop.environment import PartialBoot

    if raised:
        env.boot_error = PartialBoot(HELPERS[:2])
    else:
        env.helpers = HELPERS[:2]
    start(service, "one")
    service.wait_for_jobs("one", 3)
    assert service.receipt("one")["state"] == "failed"
    path = service.origin._path(service._room("one").origin_id)
    assert path.read_bytes() == PNG
    # These two helpers never got a card, so they have no records to check.
    assert service.take_back("one")["status"] == "no_helpers"
    assert not path.exists()
    assert not any(c[0] in ("make", "take_back") for c in env.calls)


def test_api_retry_after_broker_error(service, env):
    app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
    base, auth = workshop(app)
    wid = base.split("/")[-1]
    service.put_picture(wid, PNG)
    service.grant(wid)
    for request in drafts(service.events(wid)):
        service.approve(wid, request)
    service.wait_for_jobs(wid, 3)
    take_back = env.take_back

    def interrupt(*args):
        env.take_back = take_back
        raise OSError("gateway detail")

    env.take_back = interrupt
    _, error = call(app, "POST", base + "/takeback", 500, auth=auth)
    assert error["error"] == "internal" and "gateway detail" not in str(error)
    _, result = call(app, "POST", base + "/takeback", auth=auth)
    assert result["status"] == "complete"


def test_pin_every_template_before_grant(service, env, monkeypatch):
    from services.renderer_py.render import approved_recipe

    grant = Ledger.grant

    def check(ledger, asset):
        assert ledger.revision == 0
        for template in TEMPLATES:
            saved = ledger.pinned_recipe(template, asset)
            assert saved and json.loads(saved) == approved_recipe(template)
        return grant(ledger, asset)

    monkeypatch.setattr(Ledger, "grant", check)
    ready(service)
    service.take_back("one")
    with closing(Ledger(env.path)) as ledger:
        report = ledger.accounting(DIGEST, ledger.revision)
        assert report["K"] == report["N"] > 0
        for row in report["rows"]:
            assert row["release_check"] is True
            assert row["status"] == "passed"


@pytest.mark.parametrize("step", ["start", "boot"])
def test_no_helpers_withdrawal(service, env, step):
    service.create("one", None)
    asset = service.put_picture("one", PNG)
    path = service.origin._path(asset)
    assert path.read_bytes() == PNG
    if step == "start":

        def fail():
            raise RuntimeError("cannot start")

        service._room("one").worker.start = fail
        with pytest.raises(RuntimeError, match="cannot start"):
            service.grant("one")
    else:
        env.boot_error = OSError("not started")
        service.grant("one")
        service.wait_for_jobs("one", 3)
    assert service.receipt("one")["state"] == "failed"
    result = service.take_back("one")
    assert service.receipt("one")["state"] == "failed"
    assert result["status"] == service.receipt("one")["takeback"] == "no_helpers"
    assert not path.exists() and path.with_suffix(".gone").exists()
    with closing(Ledger(env.path)) as ledger:
        assert ledger.accounting(DIGEST, result["revision"])["N"] == 0
    assert not any(c[0] in ("take_back", "rebuild") for c in env.calls)
    assert service.numbers()["takebacks_completed"] == 0
    service.take_back("one")
    rows = [json.loads(line) for line in service.events("one").stream(0, 0)]
    assert [(r["name"], r["data"]) for r in rows] == [
        ("takeback.committed", {"revision": result["revision"]}),
        ("receipt.ready", {"status": "no_helpers"}),
        ("receipt.ready", {"status": "no_helpers"}),
    ]


@pytest.mark.parametrize("status", ["incomplete", "superseded"])
def test_retry_only_publishes_current_attempt(service, env, status):
    make_nothing(env)
    env.status = status
    start(service, "one")
    service.wait_for_jobs("one", 3)
    service.take_back("one")
    receipt = service.receipt("one")
    assert receipt["takeback"] == status
    assert receipt["state"] == "failed"
    assert not service.numbers()["takebacks_completed"]
    log = service.events("one")
    before = [json.loads(line) for line in log.stream(0, 0)]
    assert "fetch.denied" in [row["name"] for row in before]
    env.events.extend(
        [
            {"event": "takeback.resumed"},
            {"event": "policy.loaded", "helper": HELPERS[1]},
            {"event": "download.cut", "helper": HELPERS[1]},
        ]
    )
    env.status = "complete"
    service.take_back("one")
    after = [json.loads(line) for line in log.stream(before[-1]["seq"], 0)]
    assert [(r["name"], r["data"]) for r in after] == [
        ("policy.loaded", {"helper": HELPERS[1]}),
        ("download.cut", {"helper": HELPERS[1]}),
        *[("card.rebuilt", dict(card=f"c{n + 8}", replaces=f"c{n}")) for n in range(1, 7)],
        ("receipt.ready", {"status": "complete"}),
    ]
    assert service.receipt("one")["state"] == "done"
    assert service.numbers()["takebacks_completed"] == 1
    with pytest.raises(WrongState):
        service.take_back("one")


def test_close_removes_origin_while_boot_is_blocked(service, env):
    began, finish = Event(), Event()

    def boot():
        began.set()
        assert finish.wait(5)
        return HELPERS

    env.boot = boot
    start(service, "one")
    path = service.origin._path(service._room("one").origin_id)
    try:
        assert began.wait(1)
        assert path.read_bytes() == PNG
        service.close()
        assert not path.exists()
        assert not env.stopped.is_set()
    finally:
        finish.set()
    wait_for_eviction(service, "one")


def test_hung_teardown_does_not_block_expiry(tmp_path, env):
    began, finish = Event(), Event()
    other = replace(env, calls=[], stopped=Event())

    def hang():
        env.calls.append(("hang",))
        began.set()
        assert finish.wait(5)
        return {}

    env.teardown = hang
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    factory = {"one": env.factory, "two": other.factory}
    with closing(Workshops(config, lambda wid, path: factory[wid](wid, path))) as service:
        remaining = 10
        for wid in factory:
            service.create(wid, None, remaining=lambda: remaining)
        path = service.origin._path(service.put_picture("two", PNG))
        assert path.read_bytes() == PNG
        remaining = 0
        try:
            assert service.status()["workshops_open"] == 0
            assert began.wait(1)
            assert other.stopped.wait(1)
            assert not path.exists()
            wait_for_eviction(service, "two")
            assert "one" in service._rooms
            assert env.calls.count(("hang",)) == 1
        finally:
            finish.set()
        wait_for_eviction(service, "one")


def test_close_records_unfinished_teardown_for_restart(service, env, tmp_path):
    import shutil

    began, finish = Event(), Event()

    def hang():
        began.set()
        assert finish.wait(6)
        return {}

    env.teardown = hang
    service.create("one", None)
    asset = service.put_picture("one", PNG)
    snapshot = tmp_path / "restart"
    try:
        service.close()
        assert began.is_set()
        assert not service.origin._path(asset).exists()
        shutil.copytree(service.config.evidence_root, snapshot)
    finally:
        finish.set()
    wait_for_eviction(service, "one")
    recovered = replace(env, calls=[], stopped=Event())
    config = replace(service.config, evidence_root=snapshot)
    with closing(Workshops(config, recovered.factory)) as restarted:
        assert recovered.stopped.wait(2)
        wait_for_eviction(restarted, "one")
        assert recovered.path == snapshot / env.path.parent.name / "ledger.db"
        assert not recovered.path.exists()
    assert recovered.calls == [("create", "one"), ("teardown",)]
    with closing(Workshops(config, recovered.factory)):
        pass
    assert recovered.calls.count(("teardown",)) == 1


def crash_copy(service, tmp_path):
    """Copy the disk as a hard crash leaves it: no retire, no close, no teardown."""
    import shutil

    snapshot = tmp_path.parent / (tmp_path.name + "-crash")
    shutil.copytree(tmp_path, snapshot)
    return replace(service.config, origin_root=snapshot, evidence_root=snapshot / "evidence")


def test_a_crash_after_storing_the_picture_removes_it_on_restart(service, env, tmp_path):
    service.create("one", None)
    asset = service.put_picture("one", PNG)
    config = crash_copy(service, tmp_path)
    stored = PictureApp(config.origin_root)._path(asset)
    assert stored.read_bytes() == PNG
    recovered = replace(env, calls=[], stopped=Event())
    with closing(Workshops(config, recovered.factory)) as restarted:
        assert not stored.exists()
        assert stored.with_suffix(".gone").exists()
        assert recovered.stopped.wait(2)
        wait_for_eviction(restarted, "one")
    assert recovered.calls == [("create", "one"), ("teardown",)]


@pytest.mark.parametrize("origin", [7, "../x", "short", "-" + "a" * 30])
def test_a_teardown_record_with_a_bad_origin_is_refused(service, env, tmp_path, origin):
    service.create("one", None)
    service.put_picture("one", PNG)
    config = crash_copy(service, tmp_path)
    [record] = config.evidence_root.glob("tmp*/teardown.json")
    record.write_text(json.dumps(json.loads(record.read_text()) | {"origin": origin}))
    with pytest.raises(ValueError, match="Invalid teardown record"):
        Workshops(config, env.factory)


def test_a_crash_after_a_completed_take_back_keeps_its_ledger(service, env, tmp_path):
    make_nothing(env)
    start(service, "one")
    service.wait_for_jobs("one", 3)
    result = service.take_back("one")
    assert result["status"] == "complete"
    config = crash_copy(service, tmp_path)
    [record] = config.evidence_root.glob("tmp*/teardown.json")
    assert json.loads(record.read_text())["keep_ledger"] is True
    ledger = record.parent / "ledger.db"
    recovered = replace(env, calls=[], stopped=Event())
    with closing(Workshops(config, recovered.factory)) as restarted:
        assert recovered.stopped.wait(2)
        wait_for_eviction(restarted, "one")
    assert ledger.is_file() and not record.exists()
    with closing(Ledger(ledger)) as kept:
        assert kept.accounting(DIGEST, result["revision"])["N"] == 6


def test_the_record_exists_before_the_picture_is_stored(service, monkeypatch):
    service.create("one", None)
    real_put = service.origin.put

    def put(asset, data):
        [record] = service.config.evidence_root.glob("tmp*/teardown.json")
        assert json.loads(record.read_text())["origin"] == asset
        real_put(asset, data)

    monkeypatch.setattr(service.origin, "put", put)
    service.put_picture("one", PNG)


def test_a_crash_mid_upload_leaves_no_partial_picture_after_restart(service, env, tmp_path):
    service.create("one", None)
    asset = service.put_picture("one", PNG)
    config = crash_copy(service, tmp_path)
    stored = PictureApp(config.origin_root)._path(asset)
    stored.unlink()
    partial = stored.with_suffix(".part")
    partial.write_bytes(PNG[:10])
    with closing(Workshops(config, replace(env, calls=[], stopped=Event()).factory)):
        assert not partial.exists() and not stored.exists()
        assert stored.with_suffix(".gone").exists()


def test_a_restart_tolerates_a_missing_origin_folder(service, env, tmp_path):
    import shutil

    service.create("one", None)
    asset = service.put_picture("one", PNG)
    config = crash_copy(service, tmp_path)
    shutil.rmtree(PictureApp(config.origin_root).directory)
    with closing(Workshops(config, replace(env, calls=[], stopped=Event()).factory)):
        assert PictureApp(config.origin_root)._path(asset).with_suffix(".gone").exists()


def test_a_retry_first_removes_the_failed_upload(service, monkeypatch):
    from services.workshop import service as module

    service.create("one", None)
    real_put, real_withdraw = service.origin.put, module._withdraw_origin
    first = []

    def put_then_fail(asset, data):
        first.append(asset)
        real_put(asset, data)
        raise OSError("disk went away")

    failures = [OSError("still busy")]

    def withdraw_fails_once(root, asset):
        if failures:
            raise failures.pop()
        real_withdraw(root, asset)

    with monkeypatch.context() as patch:
        patch.setattr(service.origin, "put", put_then_fail)
        patch.setattr(module, "_withdraw_origin", withdraw_fails_once)
        with pytest.raises(OSError):
            service.put_picture("one", PNG)
    [failed] = first
    assert service.origin._path(failed).exists()
    second = service.put_picture("one", PNG)
    assert second != failed
    assert not service.origin._path(failed).exists()
    assert service.origin._path(failed).with_suffix(".gone").exists()
    [record] = service.config.evidence_root.glob("tmp*/teardown.json")
    assert json.loads(record.read_text())["origin"] == second


def test_a_failed_record_write_leaves_no_pending_id(service, monkeypatch):
    from services.workshop.service import _Workshop

    service.create("one", None)
    real_save = _Workshop.save_teardown
    with monkeypatch.context() as patch:

        def fail(room, *args, **kwargs):
            raise OSError("no space")

        patch.setattr(_Workshop, "save_teardown", fail)
        with pytest.raises(OSError):
            service.put_picture("one", PNG)
    folder = service.origin.directory
    assert not folder.exists() or list(folder.iterdir()) == []
    asset = service.put_picture("one", PNG)
    [record] = service.config.evidence_root.glob("tmp*/teardown.json")
    assert json.loads(record.read_text())["origin"] == asset
    assert _Workshop.save_teardown is real_save


def test_a_failed_completion_record_publishes_no_result(service, env, monkeypatch):
    from services.workshop.service import _Workshop

    make_nothing(env)
    start(service, "one")
    service.wait_for_jobs("one", 3)
    real_save = _Workshop.save_teardown

    def fail_when_keeping(room, *args, **kwargs):
        if kwargs.get("keep"):
            raise OSError("no space")
        return real_save(room, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(_Workshop, "save_teardown", fail_when_keeping)
        with pytest.raises(OSError):
            service.take_back("one")
    assert "takeback" not in service.receipt("one")
    assert service.numbers()["takebacks_completed"] == 0
    names = [json.loads(line)["name"] for line in service.events("one").stream(0, 0)]
    # The withdrawal did happen, so the page may show it. It may not show an outcome.
    assert "receipt.ready" not in names and "card.rebuilt" not in names
    assert service.take_back("one")["status"] == "complete"


def test_unlink_does_not_block_another_upload(tmp_path, env, monkeypatch):
    from pathlib import Path

    began, finish = Event(), Event()
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence", workshops_max=2)
    with closing(Workshops(config, env.factory)) as service, ThreadPoolExecutor(1) as pool:
        remaining = 10
        service.create("one", None, remaining=lambda: remaining)
        service.create("two", None)
        path = service.origin._path(service.put_picture("one", PNG))
        unlink = Path.unlink

        def paused(target, **kwargs):
            if target == path:
                began.set()
                assert finish.wait(4)
            return unlink(target, **kwargs)

        monkeypatch.setattr(Path, "unlink", paused)
        remaining = 0
        try:
            assert service.status()["workshops_open"] == 1
            assert began.wait(1)
            asset = pool.submit(service.put_picture, "two", PNG).result(timeout=1)
            assert service.origin._path(asset).read_bytes() == PNG
        finally:
            finish.set()


def test_recovery_keeps_completed_evidence_without_counting_again(service, env):
    make_nothing(env)
    start(service, "one")
    service.wait_for_jobs("one", 3)
    result = service.take_back("one")
    began, finish = Event(), Event()

    def hang():
        began.set()
        assert finish.wait(5)
        return {}

    env.teardown = hang
    try:
        service.close()
        assert began.is_set()
        record = env.path.parent / "teardown.json"
        saved = record.read_bytes()
    finally:
        finish.set()
    wait_for_eviction(service, "one")
    assert not record.exists()
    record.write_bytes(saved)
    recovered = replace(env, calls=[], stopped=Event())
    with closing(Workshops(service.config, recovered.factory)) as restarted:
        assert recovered.stopped.wait(1)
        wait_for_eviction(restarted, "one")
        assert restarted.numbers()["takebacks_completed"] == 0
        assert env.path.is_file() and not record.exists()
        with closing(Ledger(env.path)) as ledger:
            assert ledger.accounting(DIGEST, result["revision"])["N"] == 6


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_receipt_requires_verified_replacements(service, env, status):
    from services.workshop.environment import RebuildOutcome

    def staged(asset, revision):
        results = []
        with closing(Ledger(env.path)) as ledger:
            for job in ledger.pending():
                ledger.render(job.version, lambda _: b"unverified")
                ledger.collect(job.version)
                if status == "failed":
                    ledger.mark_failed(job.version)
                results.append(RebuildOutcome(job.version, job.replaces, None, status))
        return results

    ready(service)
    env.rebuild = staged
    env.status = "incomplete"
    service.take_back("one")
    receipt = service.receipt("one")
    assert receipt["K"] == 0 and receipt[status] == receipt["N"] > 0
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    reasons = {
        e["data"]["card"]: e["data"]["reason"] for e in events if e["name"] == "card.not_rebuilt"
    }
    cards = {item["card"]: item for item in receipt["cards"]}
    for row in receipt["rows"]:
        replacement = f"c{row['replacement_version_id']}"
        assert reasons[replacement] == status
        for card in (replacement, f"c{row['old_version_id']}"):
            assert cards[card] == dict(card=card, state="not_rebuilt", reason=status)
            with pytest.raises(UnknownCard):
                service.card("one", card)


def test_passed_replacement_with_picture_dependency_is_unavailable(service, env, monkeypatch):
    ready(service)
    rebuild = env.rebuild
    blocked = []

    def retain_picture(asset, revision):
        outcomes = rebuild(asset, revision)
        item = outcomes[0]
        assert item.card_bytes and not item.reason
        with closing(Ledger(env.path)) as ledger:
            assert ledger.version_digest(item.version) == sha256(item.card_bytes).hexdigest()
        blocked.append(item.version)
        manifest = Ledger.manifest
        monkeypatch.setattr(
            Ledger, "manifest", lambda db, v: (asset,) if v == item.version else manifest(db, v)
        )
        return outcomes

    env.rebuild = retain_picture
    service.take_back("one")
    (version,) = blocked
    receipt = service.receipt("one")
    [row] = [r for r in receipt["rows"] if r["replacement_version_id"] == version]
    assert row["status"] == "passed"
    card = f"c{version}"
    assert dict(card=card, state="not_rebuilt", reason="unverified") in receipt["cards"]
    with pytest.raises(UnknownCard):
        service.card("one", card)


def test_matching_bytes_without_a_passed_release_check_are_not_rebuilt(service, env):
    from services.workshop.environment import RebuildOutcome

    data = b"looks-clean"

    def staged(asset, revision):
        results = []
        with closing(Ledger(env.path)) as ledger:
            for job in ledger.pending():
                ledger.render(job.version, lambda _: data)
                ledger.collect(job.version)
                assert ledger.version_digest(job.version) == sha256(data).hexdigest()
                results.append(RebuildOutcome(job.version, job.replaces, data, None))
        return results

    ready(service)
    env.rebuild = staged
    env.status = "incomplete"
    service.take_back("one")
    receipt = service.receipt("one")
    assert receipt["K"] == 0 and receipt["pending"] == receipt["N"] > 0
    cards = {item["card"]: item for item in receipt["cards"]}
    for row in receipt["rows"]:
        card = f"c{row['replacement_version_id']}"
        assert cards[card] == dict(card=card, state="not_rebuilt", reason="pending")
        with pytest.raises(UnknownCard):
            service.card("one", card)


@pytest.mark.parametrize("interrupt", ["first", "all"])
def test_retry_after_delivery(service, env, monkeypatch, interrupt):
    ready(service)
    send = Ledger.send
    rebuild = env.rebuild

    def after_first(ledger, version, fence):
        send(ledger, version, fence)
        raise OSError("lost outcome")

    def after_all(*args):
        rebuild(*args)
        raise OSError("lost outcome")

    with monkeypatch.context() as patch:
        if interrupt == "first":
            patch.setattr(Ledger, "send", after_first)
        else:
            patch.setattr(env, "rebuild", after_all)
        with pytest.raises(OSError, match="lost outcome"):
            service.take_back("one")
    with closing(Ledger(env.path)) as ledger:
        report = ledger.accounting(DIGEST, ledger.revision)
        assert report["N"] > 1
        assert report["K"] == (1 if interrupt == "first" else report["N"])
    assert service.receipt("one")["state"] == "ready"
    assert service.take_back("one")["status"] == "complete"
    receipt = service.receipt("one")
    assert receipt["N"] == receipt["K"] == report["N"]
    assert len({r["card"] for r in receipt["cards"]}) == len(receipt["cards"])
    events = [json.loads(line) for line in service.events("one").stream(0, 0)]
    rebuilt = [e["data"]["card"] for e in events if e["name"] == "card.rebuilt"]
    assert len(rebuilt) == len(set(rebuilt)) == report["N"]
    with closing(Ledger(env.path)) as ledger:
        sent = Counter(v for v, _, _ in ledger.releases())
        for row in receipt["rows"]:
            version = row["replacement_version_id"]
            assert sent[version] == 1
            data = service.card("one", f"c{version}")
            assert sha256(data).hexdigest() == ledger.version_digest(version)


def test_boot_runs_without_grant_lock(service, env):
    service.create("one", None)
    service.put_picture("one", PNG)
    room = service._room("one")
    observed = Event()
    acquired = []
    start_worker = room.worker.start

    def boot():
        acquired.append(room.changed.acquire(blocking=False))
        if acquired[-1]:
            room.changed.release()
        observed.set()
        return []

    def start_and_wait():
        start_worker()
        assert observed.wait(1)

    env.boot = boot
    room.worker.start = start_and_wait
    service.grant("one")
    service.wait_for_jobs("one", 3)
    assert acquired == [True]


def test_expiry_during_worker_start(service, env):
    remaining = 10
    service.create("one", None, remaining=lambda: remaining)
    asset = service.put_picture("one", PNG)
    room = service._room("one")
    began, finish = Event(), Event()
    start_worker = room.worker.start

    def paused():
        began.set()
        assert finish.wait(4)
        start_worker()

    room.worker.start = paused
    with ThreadPoolExecutor(2) as pool:
        grant = pool.submit(service.grant, "one")
        try:
            assert began.wait(1)
            remaining = 0
            assert service.status()["workshops_open"] == 0
            with room.changed:
                assert room.changed.wait_for(lambda: room.retired, timeout=1)
            assert not service.origin._path(asset).exists()
            assert not env.stopped.wait(0.2)
        finally:
            finish.set()
        grant.result()
    wait_for_eviction(service, "one")
    assert ("boot",) not in env.calls


def test_take_back_checks_state_under_lock(service, env, monkeypatch):
    make_nothing(env)
    start(service, "one")
    service.wait_for_jobs("one", 3)
    room = service._room("one")
    require = room.require
    checked = Event()

    def competing_reader():
        if not room.changed.acquire(blocking=False):
            return False
        room.changed.release()
        return True

    def inspect(*states):
        require(*states)
        assert not pool.submit(competing_reader).result(timeout=1)
        checked.set()

    with ThreadPoolExecutor(1) as pool:
        monkeypatch.setattr(room, "require", inspect)
        service.take_back("one")
    assert checked.is_set()


def test_origin_retirement_failure_still_stops_environment(service, env, monkeypatch):
    service.create("one", None)
    asset = service.put_picture("one", PNG)
    room = service._room("one")

    def fail(*args):
        raise OSError("origin unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("services.workshop.service._withdraw_origin", fail)
        with pytest.raises(ExceptionGroup):
            service.close()
        assert env.stopped.wait(1)
        assert room.marker.exists() and "one" in service._rooms
    wait_for_eviction(service, "one")
    assert not service.origin._path(asset).exists()
    assert env.calls.count(("teardown",)) == 1


def test_evidence_root_is_exclusive_until_cleanup_ends(service, env, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(service.config.evidence_root, target_is_directory=True)
    config = replace(service.config, evidence_root=alias)

    def check_busy():
        with (
            pytest.raises(ValueError, match="EVIDENCE_ROOT"),
            closing(Workshops(config, env.factory)),
        ):
            pytest.fail("Second worker claimed the evidence root")

    check_busy()
    finish = Event()
    env.teardown = lambda: finish.wait(5)
    service.create("one", None)
    try:
        service.close()
        check_busy()
    finally:
        finish.set()
    service._cleaner.join(3)
    assert not service._cleaner.is_alive()
    with closing(Workshops(config, env.factory)) as owner:
        assert owner.status()["workshops_open"] == 0


@pytest.fixture
def idle(service):
    now = [0.0]
    service.clock = lambda: now[0]
    return now


def ask(service):
    """Ask for the only slot, and say whether the holder kept it."""
    with pytest.raises(Busy):
        service.create("asker", None)
    return service.status()["workshops_open"] == 1


def test_idle_slot_removes_picture_and_ledger(service, env, idle):
    service.create("one", None)
    picture = service.origin._path(service.put_picture("one", PNG))
    ledger = env.path
    assert picture.is_file() and ledger.is_file()
    idle[0] = 119
    assert ask(service)
    idle[0] = 120
    assert not ask(service)
    wait_for_eviction(service, "one")
    assert not picture.exists() and not ledger.exists()
    assert env.calls.count(("teardown",)) == 1
    service.create("two", None)


def test_idle_visitor_keeps_the_slot_while_nobody_asks(service, idle):
    service.create("one", None)
    idle[0] = 1700
    assert service.receipt("one")["state"] == "new"
    assert ask(service)


def test_idle_release_ends_only_the_longest_idle(service, env, idle):
    finish = Event()
    env.teardown = lambda: finish.wait(5)
    service.config = replace(service.config, workshops_max=3)
    for now, wid in enumerate(("one", "two", "three")):
        idle[0] = now
        service.create(wid, None)
    idle[0] = 3
    assert service.receipt("one")  # The oldest workshop is not the one that is idle longest.
    idle[0] = 500
    try:
        for _ in range(2):
            with pytest.raises(Busy):
                service.create("asker", None)
            assert service.status()["workshops_open"] == 2
    finally:
        finish.set()
    wait_for_eviction(service, "two")
    service.create("asker", None)
    assert service.receipt("one") and service.receipt("three")


def test_idle_finished_slot_keeps_proof(service, env, idle):
    ready(service)
    service.take_back("one")
    idle[0] = 100
    assert service.receipt("one")["state"] == "done"
    idle[0] = 219
    assert ask(service)
    idle[0] = 220
    assert not ask(service)
    wait_for_eviction(service, "one")
    assert env.path.is_file()
    service.create("two", None)


def test_idle_poll_lasts_until_last_stream_closes(service, idle):
    service.create("one", None)
    service._rooms["one"].state = "granting"
    log = service.events("one")
    log.append("workshop.ready", {})
    with closing(log.stream(0, 25)) as first, closing(log.stream(0, 25)) as second:
        assert next(first) == next(second)
        idle[0] = 150
        assert ask(service)
        first.close()
        # The second poll carried the last event. It still holds the workshop, and its end
        # gives the visitor the full idle time.
        service._rooms["one"].state = "ready"
        idle[0] = 300
        assert ask(service)
    idle[0] = 419
    assert ask(service)
    idle[0] = 420
    assert not ask(service)


@pytest.mark.parametrize("state", ["granting", "taking_back"])
def test_idle_never_ends_a_workshop_that_is_still_working(service, idle, state):
    service.create("one", None)
    room = service._rooms["one"]
    room.state = state
    idle[0] = 1000
    with pytest.raises(Busy) as error:
        service.create("asker", None)
    assert (error.value.reason, error.value.retry_after) == ("session", 800)
    assert service.status()["workshops_open"] == 1


@pytest.mark.parametrize("final", ["ready", "failed"])
def test_idle_time_starts_when_the_cards_are_finished(service, env, idle, final):
    finish, make = Event(), env.make_card

    def slow(job, on_request):
        outcome = make(job, on_request)
        assert finish.wait(5)
        if final == "failed":
            raise OSError("stopped")
        return outcome

    env.make_card = slow
    start(service, "one")
    room = service._rooms["one"]
    states, touch = [], room.touch

    def record():
        states.append(room.state)
        touch()

    room.touch = record
    try:
        for request in drafts(service.events("one")):
            service.approve("one", request)
        idle[0] = 1000
        assert ask(service)
        idle[0] = 1009  # The page is asleep when the cards finish.
    finally:
        finish.set()
    room.worker.join(5)
    assert room.state == final
    # The idle time is set first. No visitor can see a finished room with an old one.
    assert states == ["granting"]
    idle[0] = 1128
    assert ask(service)
    idle[0] = 1129
    assert not ask(service)


def test_idle_slot_that_is_still_open_is_not_called_closing(service, idle):
    service.create("one", None)
    idle[0] = 120  # The idle time ran out after the check for idle workshops.
    with service._lock:
        error = service._busy()
    assert (error.reason, error.retry_after) == ("idle", 1)


@pytest.mark.parametrize("state", ["new", "picture", "ready", "failed", "done"])
def test_idle_tab_that_only_polls_gives_up_its_slot(service, idle, state):
    service.create("one", None)
    service._rooms["one"].state = state
    log = service.events("one")
    log.append("workshop.ready", {})
    idle[0] = 119
    with closing(log.stream(0, 25)) as poll:
        next(poll)
        assert ask(service)
        idle[0] = 120
        assert not ask(service)


def test_idle_during_upload(service, idle, monkeypatch):
    service.create("one", None)
    put = service.origin.put

    def slow(*args):
        idle[0] = 130
        assert ask(service)
        return put(*args)

    monkeypatch.setattr(service.origin, "put", slow)
    service.put_picture("one", PNG)
    idle[0] = 249
    assert ask(service)
    idle[0] = 250
    assert not ask(service)


def test_idle_cannot_extend_session(service, idle):
    service.create("one", None, remaining=lambda: 75 - idle[0])
    service._rooms["one"].state = "granting"
    log = service.events("one")
    log.append("workshop.ready", {})
    with closing(log.stream(0, 25)) as poll:
        next(poll)
        idle[0] = 73.5
        with pytest.raises(Busy) as error:
            service.create("two", None)
        assert error.value.retry_after == 2
        service._rooms["one"].state = "ready"  # Lets the cleaner finish this stand-in.
        idle[0] = 75
        assert service.status()["workshops_open"] == 0


def test_slot_reserved_during_cleanup(service, env, idle):
    began, finish = Event(), Event()

    def teardown():
        began.set()
        assert finish.wait(3)

    env.teardown = teardown
    service.create("one", None, remaining=lambda: 10 - idle[0])
    idle[0] = 10
    try:
        assert service.status()["workshops_open"] == 0
        assert began.wait(2)
        with pytest.raises(Busy) as error:
            service.create("two", None)
        assert error.value.retry_after > 0
    finally:
        finish.set()
    wait_for_eviction(service, "one")
    service.create("two", None)


def test_slot_in_cleanup_spares_an_idle_visitor(service, env, idle):
    finish = Event()
    env.teardown = lambda: finish.wait(3)
    service.config = replace(service.config, workshops_max=2)
    service.create("one", None)
    service.create("two", None, remaining=lambda: 200 - idle[0])
    idle[0] = 200
    try:
        with pytest.raises(Busy) as error:
            service.create("asker", None)
        assert error.value.reason == "cleanup"
        assert service.receipt("one")["state"] == "new"
    finally:
        finish.set()


def test_slot_race(service, idle):
    from threading import Barrier

    start_line = Barrier(20, timeout=5)

    def attempt(wid):
        start_line.wait()
        try:
            service.create(str(wid), None)
        except Busy as error:
            return error
        return None

    with ThreadPoolExecutor(20) as pool:
        outcomes = list(pool.map(attempt, range(20)))
    assert outcomes.count(None) == service.status()["workshops_open"] == 1
    assert all(error.retry_after > 0 for error in outcomes if error)


def test_slot_api_over_worker(service, idle, monkeypatch):
    from io import BytesIO

    from services.api import remote
    from services.worker.server import WorkerServer
    from tests.worker.test_rpc import connect

    with WorkerServer("rpc", service, 42, peer_uid=lambda _: 42, bind_and_activate=False) as server:
        monkeypatch.setattr(remote, "_connect", lambda _: connect(server))
        app = ApiApp(remote.RemoteWorkshops("rpc"), Sessions(secrets.token_bytes(32)), ORIGIN)
        base, auth = workshop(app)
        idle[0] = 90.5
        call(app, "GET", base + "/receipt", 401)
        headers, error = call(app, "POST", "/v1/workshops", 503, HTTP_ORIGIN=ORIGIN)
        assert headers["Retry-After"] == "30"
        assert headers["Access-Control-Expose-Headers"] == "Retry-After"
        assert error["error"] == "busy" and "about 30 seconds" in error["fix"]

        idle[0] = 100
        call(app, "GET", base + "/events?after=0&wait=0", auth=auth)
        headers, _ = call(app, "POST", "/v1/workshops", 503)
        assert headers["Retry-After"] == "20"

        class SlowBody(BytesIO):
            def read1(self, size):
                idle[0] = 240
                assert ask(service)
                return super().read1(size)

        call(
            app,
            "POST",
            base + "/approve",
            400,
            auth=auth,
            body=b"{}",
            **{"wsgi.input": SlowBody(b"{}")},
        )
        idle[0] = 359
        assert ask(service)
        idle[0] = 360
        assert not ask(service)
        call(app, "GET", base + "/receipt", 401, auth=auth)


def test_old_log_cannot_reset_idle_time_for_a_new_room(service, idle):
    service.create("one", None)
    old = service.events("one")
    idle[0] = 120
    assert not ask(service)
    wait_for_eviction(service, "one")
    service.create("one", None)
    idle[0] = 239
    service._rooms["one"].state = "granting"
    assert not list(old.stream(0, 0))
    service._rooms["one"].state = "ready"
    idle[0] = 240
    assert not ask(service)
