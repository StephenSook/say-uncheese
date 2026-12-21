"""One unused workshop, with no gateway or real clock."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.api.service import WrongState
from services.api.session import SlotBusy
from services.ledger import Ledger
from services.workshop import service
from services.workshop.config import Config
from services.workshop.environment import PartialBoot
from tests.api.test_images import PNG

HELPERS = ["helper-1", "helper-2", "helper-3"]


class Factory:
    def __init__(self):
        self.envs = []
        self.go = Event()
        self.go.set()
        self.remove = Event()
        self.remove.set()
        self.error = None

    def __call__(self, wid, path):
        env = Mock(path=path, wid=wid, greetings={})
        self.envs.append(env)
        env.started = Event()
        env.cleaning = Event()

        def boot():
            env.marker = json.loads(path.with_name("teardown.json").read_text())
            env.started.set()
            assert self.go.wait(3)
            if self.error:
                raise self.error
            return HELPERS.copy()

        def teardown():
            env.cleaning.set()
            assert self.remove.wait(3)

        # Only the host can end a start that hangs.
        env.stop_turns.side_effect = self.go.set
        env.boot.side_effect = boot
        env.teardown.side_effect = teardown
        env.healthy.return_value = True
        env.owner_model_check.return_value = {"passed": True, "model": "scripted", "elapsed_ms": 0}
        return env


@pytest.fixture
def setup(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(service, "_RETRY_DELAY", 0.02)
    config = Config(
        tmp_path / "origin",
        "pictures.example.org",
        tmp_path / "rooms",
        ready_room=True,
        ready_room_seconds=600,
    )
    factory = Factory()
    services = []

    def start(**options):
        rooms = service.Workshops(replace(config, **options), factory)
        services.append(rooms)
        return rooms

    yield start, factory, clock, config.evidence_root
    factory.go.set()
    factory.remove.set()
    for rooms in services:
        rooms.close()
        assert not rooms._cleaner.is_alive()


def wait(rooms, condition):
    with rooms._lock:
        assert rooms._lock.wait_for(condition, timeout=2)


def spare(rooms):
    wait(rooms, lambda: "" in rooms._rooms and rooms._rooms[""].state == "spare")
    room = rooms._rooms[""]
    assert room.env.started.wait(1)
    return room


def test_spare_is_private_and_passes_to_one_visitor(setup):
    start, factory, clock, root = setup
    rooms = start()
    room = spare(rooms)
    env = room.env
    assert room.sender is None and not room.wid and not room.origin_id and not room.digest
    assert room.remaining() == 600
    assert env.marker == {"workshop": "", "keep_ledger": False, "origin": ""}
    with closing(Ledger(room.path)) as ledger:
        assert not ledger.db.execute("SELECT * FROM current_consent").fetchall()
    assert rooms.status() == {"workshops_open": 0}
    assert rooms.numbers() == dict(workshops_open=0, cards_made=0, takebacks_completed=0)
    with pytest.raises(WrongState):
        rooms.events(room.wid)
    clock.now += 500
    race = Barrier(2, timeout=1)

    def visit(wid):
        race.wait()
        try:
            rooms.create(wid, wid.upper(), remaining=lambda: 900 - clock.now)
        except SlotBusy:
            return None
        return wid

    with ThreadPoolExecutor(2) as pool:
        winners = list(filter(None, pool.map(visit, ["a", "b"])))
    (wid,) = winners
    visitor = rooms._room(wid)
    assert visitor is room and visitor.env is env and visitor.path == env.path
    assert visitor.sender == wid.upper() and visitor.state == "new"
    assert visitor.remaining() == 300 and visitor.idle_until == clock.now + 120
    assert not list(rooms.events(wid).stream(0, 0))
    assert json.loads(room.marker.read_text())["workshop"] == wid
    assert rooms.numbers()["workshops_open"] == rooms.status()["workshops_open"] == 1
    env.adopt.assert_called_once_with(wid)
    clock.now += 101
    assert rooms._room(wid) is room
    factory.remove.clear()
    clock.now = 900
    rooms._expire()
    assert env.cleaning.wait(1)
    assert len(factory.envs) == 1
    factory.remove.set()
    new = spare(rooms)
    assert new.path != room.path and new.env is not env and not room.path.exists()
    assert len(factory.envs) == 2


def test_a_starting_spare_is_never_given_away(setup):
    start, factory, clock, root = setup
    factory.go.clear()
    rooms = start()
    room = spare(rooms)
    for _ in range(2):
        with pytest.raises(SlotBusy) as caught:
            rooms.create("visitor", None)
        assert (caught.value.reason, caught.value.retry_after) == ("starting", 10)
    assert rooms._rooms == {"": room} and not room.expired and room.state == "spare"
    room.env.healthy.assert_not_called()
    room.env.adopt.assert_not_called()
    room.env.stop_turns.assert_not_called()
    factory.go.set()
    room.boot_result.result(timeout=1)
    rooms.create("visitor", None)
    assert rooms._room("visitor") is room
    room.env.boot.assert_called_once()


def test_a_start_that_hangs_gives_up_the_slot(setup):
    start, factory, clock, root = setup
    factory.go.clear()
    factory.error = PartialBoot(HELPERS[1:])
    rooms = start()
    room = spare(rooms)
    clock.now += 299
    with rooms._lock:
        rooms._wake()
        assert not rooms._lock.wait_for(lambda: room.expired, 0.1)
    room.env.stop_turns.assert_not_called()
    clock.now += 1
    wait(rooms, lambda: not rooms._rooms)
    room.env.stop_turns.assert_called()
    room.env.teardown.assert_called_once()
    assert not room.path.exists()
    # The next try waits, so a visitor gets a room of their own meanwhile.
    assert rooms._retry_at == clock.now + 60
    rooms.create("visitor", None)
    assert rooms._room("visitor").env is factory.envs[-1] and len(factory.envs) == 2
    factory.envs[-1].boot.assert_not_called()


@pytest.mark.parametrize("event", ["none", "age", "switch", "close", "removed"])
def test_the_gateway_check_never_holds_the_registry(setup, event):
    start, factory, clock, root = setup
    rooms = start()
    room = spare(rooms)
    room.boot_result.result(timeout=1)
    checking, answer = Event(), Event()

    def slow():
        checking.set()
        assert answer.wait(3)
        return True

    room.env.healthy.side_effect = slow
    with ThreadPoolExecutor(2) as pool:
        visit = pool.submit(rooms.create, "first", None)
        try:
            assert checking.wait(1)
            # Other requests answer at once, and nobody can claim the same room.
            assert pool.submit(rooms.status).result(timeout=1) == {"workshops_open": 0}
            with pytest.raises(SlotBusy) as caught:
                pool.submit(rooms.create, "second", None).result(timeout=1)
            assert caught.value.reason == "starting"
            if event == "switch":
                (root / "ready-room.off").touch()
            elif event in ("age", "removed"):
                clock.now += 600
            elif event == "close":
                pool.submit(rooms.close).result(timeout=2)
            if event == "removed":
                wait(rooms, lambda: rooms._rooms.get("") is not room)
        finally:
            answer.set()
        if event == "none":
            visit.result(timeout=1)
            assert rooms._room("first") is room
            return
        with pytest.raises(SlotBusy):
            visit.result(timeout=1)
    room.env.adopt.assert_not_called()
    wait(rooms, lambda: room not in rooms._rooms.values())
    assert not room.path.exists()


@pytest.mark.parametrize("reason", ["failed", "unhealthy", "age", "switch"])
def test_unusable_spare_reserves_cleanup_only(setup, reason):
    start, factory, clock, root = setup
    factory.remove.clear()
    if reason == "failed":
        factory.error = OSError()
    rooms = start()
    room = spare(rooms)
    if reason == "failed":
        assert room.env.cleaning.wait(1)
    elif reason == "unhealthy":
        room.boot_result.result(timeout=1)
        room.env.healthy.return_value = False
    elif reason == "age":
        clock.now += 600
    else:
        (root / "ready-room.off").touch()
    with pytest.raises(SlotBusy) as caught:
        rooms.create("visitor", None)
    assert caught.value.reason == "cleanup"
    assert room.env.cleaning.wait(1)
    room.env.adopt.assert_not_called()
    assert rooms.numbers()["workshops_open"] == 0
    if reason == "unhealthy":
        # The visitor who comes back must not meet another spare that is still starting.
        factory.remove.set()
        wait(rooms, lambda: not rooms._rooms)
        assert rooms._retry_at == clock.now + 60
        rooms.create("visitor", None)
        assert rooms._room("visitor") is not room and len(factory.envs) == 2


def test_age_and_switch_work_without_page_reads(setup):
    start, factory, clock, root = setup
    rooms = start()
    old = spare(rooms)
    clock.now += 600
    assert old.env.cleaning.wait(1)
    wait(rooms, lambda: len(factory.envs) == 2)
    new = spare(rooms)
    assert not old.path.exists()
    switch = root / "ready-room.off"
    switch.touch()
    assert new.env.cleaning.wait(1)
    wait(rooms, lambda: not rooms._rooms)
    assert not new.path.exists()
    rooms.status()
    rooms.numbers()
    assert len(factory.envs) == 2
    rooms.create("cold", None)
    assert rooms._room("cold").env is factory.envs[-1]
    factory.envs[-1].boot.assert_not_called()
    switch.unlink()
    assert rooms.status()["workshops_open"] == 1


def test_recover_spare_before_replacing_it(setup):
    start, factory, clock, root = setup
    old = root / "tmp-crash"
    old.mkdir(parents=True)
    Ledger(old / "ledger.db").close()
    (old / "teardown.json").write_text(json.dumps(dict(workshop="", keep_ledger=False, origin="")))
    factory.remove.clear()
    rooms = start()
    wait(rooms, lambda: bool(factory.envs))
    assert factory.envs[0].cleaning.wait(1)
    factory.envs[0].boot.assert_not_called()
    assert len(factory.envs) == 1
    factory.remove.set()
    assert spare(rooms).path.parent != old
    assert not old.exists()


def test_failed_boot_backoff_and_reset(setup):
    start, factory, clock, root = setup
    factory.error = OSError()
    rooms = start()
    for i, delay in enumerate([60, 120, 240, 480, 960, 1800, 1800], start=1):
        wait(rooms, lambda i=i: not rooms._rooms and len(factory.envs) == i)
        factory.envs[-1].teardown.assert_called_once()
        assert rooms._retry_at == clock.now + delay
        clock.now += delay - 1
        with rooms._lock:
            rooms._wake()
            assert not rooms._lock.wait_for(lambda i=i: len(factory.envs) > i, 0.05)
        rooms.status()
        rooms.numbers()
        assert len(factory.envs) == i
        if i == 7:
            factory.error = None
        clock.now += 1
        with rooms._lock:
            rooms._wake()
    room = spare(rooms)
    room.boot_result.result(timeout=1)
    factory.error = OSError()
    clock.now += 600
    wait(rooms, lambda: not rooms._rooms and len(factory.envs) == 9)
    assert rooms._retry_at == clock.now + 60


def test_the_retry_delay_counts_from_the_end_of_cleanup(setup):
    start, factory, clock, root = setup
    factory.error = PartialBoot(["helper-1"])
    factory.remove.clear()
    rooms = start()
    wait(rooms, lambda: rooms._rooms[""].expired)
    assert factory.envs[-1].cleaning.wait(1)
    clock.now += 300
    factory.remove.set()
    wait(rooms, lambda: not rooms._rooms)
    assert rooms._retry_at == clock.now + 60
    rooms.create("visitor", None)
    assert rooms._room("visitor").env is factory.envs[-1] and len(factory.envs) == 2


def test_close_during_spare_boot_waits_to_tear_down(setup):
    start, factory, clock, root = setup
    factory.go.clear()
    rooms = start()
    room = spare(rooms)
    with ThreadPoolExecutor(1) as pool:
        closing_room = pool.submit(rooms.close)
        closing_room.result(timeout=2)
        room.env.stop_turns.assert_called()
    assert not room.path.exists() and len(factory.envs) == 1
    room.env.teardown.assert_called_once()


@pytest.mark.parametrize("enabled", [False, True])
def test_no_spare_when_disabled_or_switched_off(setup, enabled):
    start, factory, clock, root = setup
    if enabled:
        root.mkdir()
        (root / "ready-room.off").touch()
    rooms = start(ready_room=enabled)
    rooms.status()
    rooms.numbers()
    assert not rooms._rooms and not factory.envs
    rooms.create("visitor", None)
    factory.envs[0].boot.assert_not_called()
    assert rooms._room("visitor").state == "new"


def test_finished_boot_is_used_once_and_switch_leaves_visitor_alone(setup, monkeypatch):
    start, factory, clock, root = setup
    rooms = start()
    room = spare(rooms)
    room.boot_result.result(timeout=1)
    rooms.create("visitor", None)
    room.env.healthy.assert_called_once()
    (root / "ready-room.off").touch()
    assert rooms._room("visitor") is room
    monkeypatch.setattr(room, "prepare", Mock(return_value={}))
    rooms.put_picture("visitor", PNG)
    rooms.grant("visitor")
    rooms.wait_for_jobs("visitor", 2)
    assert room.helpers == HELPERS
    assert room.state == "ready"
    room.env.boot.assert_called_once()


def test_failed_health_probe_is_cleanup(setup):
    start, factory, clock, root = setup
    rooms = start()
    room = spare(rooms)
    room.boot_result.result(timeout=1)
    room.env.healthy.side_effect = OSError()
    with pytest.raises(SlotBusy) as caught:
        rooms.create("visitor", None)
    assert caught.value.reason == "cleanup"
    assert room.env.cleaning.wait(1)
    room.env.adopt.assert_not_called()
