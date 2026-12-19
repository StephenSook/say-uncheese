"""Exercise independent readers and producers on one log per workshop."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier, Event

import pytest

NAMES = (
    "workshop.ready",
    "grant.loaded",
    "card.queued",
    "card.fetching",
    "card.made",
    "card.failed",
    "card.released",
    "takeback.committed",
    "policy.loaded",
    "download.cut",
    "fetch.denied",
    "regrant.refused",
    "card.rebuilt",
    "card.not_rebuilt",
    "receipt.ready",
)


def new_log():
    from services.api.events import EventLog

    return EventLog()


def read(log, after=0):
    return [json.loads(line) for line in log.stream(after, wait=0)]


def test_event_shape_and_resume():
    log = new_log()
    data = {"items": []}
    for name in NAMES:
        log.append(name, data)
    data["items"].append("changed")
    events = read(log)
    assert len(events) == len(NAMES)
    for seq, (event, name) in enumerate(zip(events, NAMES, strict=True), start=1):
        assert datetime.fromisoformat(event["time"]).tzinfo == UTC
        assert event == {"seq": seq, "name": name, "data": {"items": []}, "time": event["time"]}
    assert read(log, 5) == events[5:]
    assert read(log, len(events)) == []
    assert read(log, 100) == []


@pytest.mark.parametrize(
    "name,data", [("other", {}), (NAMES[0], []), (NAMES[0], {"x": float("nan")})]
)
def test_invalid_event_does_not_consume_cursor(name, data):
    log = new_log()
    with pytest.raises(ValueError):
        log.append(name, data)
    log.append("card.queued", {})
    assert [e["seq"] for e in read(log)] == [1]


def test_writers_share_a_cursor_only_in_one_workshop():
    log, other = new_log(), new_log()
    other.append("workshop.ready", {})
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: log.append("card.made", {"i": i}), range(100)))
    events = read(log)
    assert [e["seq"] for e in events] == list(range(1, 101))
    assert sorted(e["data"]["i"] for e in events) == list(range(100))
    assert [e["name"] for e in read(other)] == ["workshop.ready"]


def test_reader_yields_without_holding_lock_and_keeps_one_deadline():
    log = new_log()
    log.append("workshop.ready", {})
    now = [1.0]
    waiting = Event()

    def clock():
        waiting.set()
        return now[0]

    stream = log.stream(0, wait=5, clock=clock)
    assert json.loads(next(stream))["seq"] == 1
    with ThreadPoolExecutor(2) as pool:
        result = pool.submit(next, stream)
        assert waiting.wait(1)
        log.append("card.made", {})
        assert json.loads(result.result(timeout=1))["seq"] == 2
        pool.submit(log.append, "receipt.ready", {}).result(timeout=1)
        assert json.loads(next(stream))["seq"] == 3
        now[0] += 5
        assert list(stream) == []


def test_empty_timeout():
    assert list(new_log().stream(0, wait=0.01)) == []


def test_two_readers_resume_during_append():
    log = new_log()
    for name in NAMES[:5]:
        log.append(name, {})
    ready = Barrier(3, timeout=3)

    def resume(cursor):
        sequence = [event["seq"] for event in read(log)[:cursor]]
        for line in log.stream(cursor, wait=3):
            event = json.loads(line)
            sequence.append(event["seq"])
            if event["seq"] >= 5:
                ready.wait()
            if event["name"] == "receipt.ready":
                break
        return sequence

    with ThreadPoolExecutor(2) as pool:
        readers = [pool.submit(resume, cursor) for cursor in (1, 4)]
        ready.wait()
        for name in NAMES[5:]:
            log.append(name, {})
            ready.wait()
        for reader in readers:
            assert reader.result() == list(range(1, len(NAMES) + 1))
