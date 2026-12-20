"""Stop card work at the same boundaries a visitor can reach."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from services.api.service import Busy, UnknownCard, WrongState
from services.ledger import Ledger
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_images import PNG
from tests.picture.wsgi import paused_download
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_service import DIGEST, HELPERS, PLAIN, start


@pytest.fixture
def workshop_pair(tmp_path):
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence")
    env = RecordingEnvironment(HELPERS[:1], b"card", PLAIN, [{"event": "takeback.committed"}])
    with closing(Workshops(config, env.factory, helper_count=1)) as service:
        yield service, env


def events(service):
    return [json.loads(line) for line in service.events("one").stream(0, 0)]


def test_take_back_during_download(workshop_pair, caplog, monkeypatch):
    service, env = workshop_pair
    # A long wait makes a join that holds the workshop lock show up as a stall: the
    # returning helper needs that lock, so the take-back must end as soon as it returns.
    monkeypatch.setattr("services.workshop.service._TAKEBACK_WAIT", 10.0)
    service.origin.chunk_size = len(PNG) // 2
    downloading, resume, returned = Event(), Event(), Event()
    make = env.make_card

    def download(job, decide):
        outcome = make(job, decide)
        chunks = paused_download(service.origin, f"/p/{job.origin_id}", job.helper)
        first = next(chunks)
        downloading.set()
        assert resume.wait(5)
        assert first + b"".join(chunks) == PNG
        returned.set()
        return outcome

    env.make_card = download
    start(service, "one")
    room = service._room("one")
    for line in room.log.stream(0, 3):
        row = json.loads(line)
        if row["name"] == "access.requested":
            service.approve("one", row["data"]["request"])
            break
    with ThreadPoolExecutor(1) as pool:
        try:
            assert downloading.wait(3)
            [job] = [call[1] for call in env.calls if call[0] == "make"]
            card = f"c{job.version}"
            take_back = pool.submit(service.take_back, "one")
            for line in room.log.stream(0, 3):
                if json.loads(line)["name"] == "takeback.committed":
                    break
            else:
                take_back.result(timeout=1)
                pytest.fail("No commitment while the download was open")
            assert service.receipt("one")["state"] == "taking_back"
            assert not take_back.done()
            with pytest.raises(WrongState):
                service.take_back("one")
        finally:
            resume.set()
        assert take_back.result(timeout=2)["status"] == "complete"
    assert returned.is_set() and not room.worker.is_alive()
    assert service.receipt("one")["state"] == "done"
    assert "failed" not in caplog.text.lower()
    with pytest.raises(UnknownCard):
        service.card("one", card)
    with closing(Ledger(env.path)) as ledger:
        assert ledger.version_digest(job.version) is None
        assert ledger.sent_versions(DIGEST) == []
        [replacement] = [
            row["replacement_version_id"]
            for row in service.receipt("one")["rows"]
            if row["old_version_id"] == job.version
        ]
        assert not ledger.manifest(replacement)
        assert service.card("one", f"c{replacement}")
    rows = events(service)
    assert [r["name"] for r in rows if r["data"].get("card") == card] == [
        "card.queued",
        "card.failed",
    ]
    assert rows[-1]["name"] == "receipt.ready"
    assert not any(r["name"] in {"card.made", "card.released"} for r in rows)


@pytest.mark.parametrize("late", ["helpers", "error"])
def test_take_back_never_waits_for_a_start(workshop_pair, late):
    service, env = workshop_pair
    began, resume = Event(), Event()
    boot = env.boot

    def paused_boot():
        began.set()
        assert resume.wait(5)
        if late == "error":
            raise OSError("no start")
        return boot()

    env.boot = paused_boot
    start(service, "one")
    room = service._room("one")
    path = service.origin._path(room.origin_id)
    try:
        assert began.wait(1)
        assert path.read_bytes() == PNG
        result = service.take_back("one")
        assert room.worker.is_alive()
        assert result["status"] == "no_helpers" and not path.exists()
        before = events(service)
        assert [(r["name"], r["data"]) for r in before] == [
            ("takeback.committed", {"revision": result["revision"]}),
            ("receipt.ready", {"status": "no_helpers"}),
        ]
    finally:
        resume.set()
    room.worker.join(timeout=3)
    assert not room.worker.is_alive()
    # A start that ends later makes no card, asks for nothing and changes no result.
    assert events(service) == before
    assert service.receipt("one")["takeback"] == "no_helpers"
    assert not any(c[0] in ("make", "take_back") for c in env.calls)


def test_take_back_lets_each_helper_get_its_first_card(workshop_pair, monkeypatch):
    service, env = workshop_pair
    drawing, resume = Event(), Event()
    render = env.render_plain

    def paused_render(template):
        drawing.set()
        assert resume.wait(5)
        return render(template)

    env.render_plain = paused_render
    monkeypatch.setattr("services.workshop.service._HANDOUT_WAIT", 0.05)
    start(service, "one")
    room = service._room("one")
    path = service.origin._path(room.origin_id)
    try:
        assert drawing.wait(3)
        # The cards exist, but no helper has one yet. The page can ask again.
        with pytest.raises(Busy):
            service.take_back("one")
        assert service.receipt("one")["state"] == "granting" and path.read_bytes() == PNG
        assert not any(row["name"] == "takeback.committed" for row in events(service))
        monkeypatch.setattr("services.workshop.service._HANDOUT_WAIT", 5)
        with ThreadPoolExecutor(1) as pool:
            take_back = pool.submit(service.take_back, "one")
            assert not room.handed
            resume.set()
            assert take_back.result(timeout=4)["status"] == "complete"
    finally:
        resume.set()
    assert room.handed == {HELPERS[0]}
    assert service.receipt("one")["state"] == "done"


@pytest.mark.parametrize("status", ["incomplete", "superseded", "error"])
def test_interrupted_take_back_never_resumes_granting(workshop_pair, monkeypatch, status):
    service, env = workshop_pair
    monkeypatch.setattr("services.workshop.service._TAKEBACK_WAIT", 0.05)
    making, resume = Event(), Event()
    make, withdraw = env.make_card, env.take_back

    def paused_make(job, decide):
        making.set()
        assert resume.wait(5)
        return make(job, decide)

    def interrupt(*args):
        resume.set()
        service.wait_for_jobs("one", 2)
        assert service.receipt("one")["state"] == "taking_back"
        if status == "error":
            raise OSError("interrupted")
        return withdraw(*args)

    env.make_card = paused_make
    env.take_back = interrupt
    env.status = status
    start(service, "one")
    try:
        assert making.wait(3)
        if status == "error":
            with pytest.raises(OSError, match="interrupted"):
                service.take_back("one")
        else:
            assert service.take_back("one")["status"] == status
    finally:
        resume.set()
    assert service.receipt("one")["state"] == "failed"
    # The card that was in flight is never handed out, and no other card is started.
    assert sum(c[0] == "make" for c in env.calls) == 1
    for row in events(service):
        if row["name"] == "card.queued" and row["data"]["picture"]:
            with pytest.raises(UnknownCard):
                service.card("one", row["data"]["card"])
    env.take_back, env.status = withdraw, "complete"
    assert service.take_back("one")["status"] == "complete"


def test_worker_outliving_the_wait_cannot_change_the_receipt(workshop_pair, monkeypatch):
    service, env = workshop_pair
    monkeypatch.setattr("services.workshop.service._TAKEBACK_WAIT", 0.05, raising=False)
    started, resume = Event(), Event()
    make = env.make_card

    def late_draft(job, decide):
        started.set()
        assert resume.wait(5)
        return make(job, decide)

    env.make_card = late_draft
    start(service, "one")
    try:
        assert started.wait(3)
        assert service.take_back("one")["status"] == "complete"
        assert service._room("one").worker.is_alive()
        before = events(service)
        assert before[-1]["name"] == "receipt.ready"
        assert sum(row["name"] == "card.failed" for row in before) == 1
    finally:
        resume.set()
    service.wait_for_jobs("one", 3)
    assert not env.decisions[HELPERS[0]].approve
    assert service.receipt("one")["state"] == "done"
    assert events(service) == before
