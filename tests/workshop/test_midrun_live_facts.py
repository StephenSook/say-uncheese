"""Replay a withdrawal before the card turn has saved its evidence."""

import json
from types import SimpleNamespace

import pytest

from services.workshop import live_facts
from tests.evidence.test_facts import BOX, HELPER, LOAD, LOAD_MS, OPEN, SHORT, STALE, at
from tests.workshop import test_live_facts as replay
from tests.workshop.test_live_facts import HELP, push

live = replay.live


@pytest.fixture
def pending(live, monkeypatch):
    attempt = live.facts.attempts[HELPER]
    files = {}
    for name in ("job.json", "log-settle.json", "summary.json"):
        path = attempt / name
        files[name] = path.read_bytes()
        path.unlink()
    live.row.update(OPEN)
    live.logs.append(at(LOAD, LOAD_MS - 10))
    live.facts.settle_seconds = 0.25
    live.facts.turn_wait_seconds = 10.0  # the fake clock never really sleeps
    clock = SimpleNamespace(elapsed=0, finish=False, finish_at=0.0)

    def sleep(seconds):
        clock.elapsed += seconds
        ready = clock.finish and clock.elapsed >= clock.finish_at
        if ready and not (attempt / "summary.json").exists():
            assert BOX in live.policies.submitted
            for name, data in files.items():
                (attempt / name).write_bytes(data)

    monkeypatch.setattr(live_facts, "time", SimpleNamespace(sleep=sleep))
    push(live)
    assert not list(attempt.iterdir())
    live.logs.append(STALE)
    live.row.update(SHORT)
    return clock, files


def test_cut_waits_for_the_turn_after_the_push(live, pending):
    clock, _ = pending
    clock.finish = True
    result = live.facts.cut(HELP)
    assert result.status == "cut"
    assert result.evidence["before"] == OPEN and result.evidence["after"] == SHORT
    assert live.facts._before[BOX][1] == LOAD_MS - 10
    assert 0 < clock.elapsed <= live.facts.settle_seconds


def test_cut_waits_for_a_turn_that_ends_after_the_settle_window(live, pending):
    # A real helper is cut mid-turn and still has to reply before it saves its records.
    clock, _ = pending
    clock.finish, clock.finish_at = True, live.facts.settle_seconds + 3.0
    result = live.facts.cut(HELP)
    assert result.status == "cut"
    assert clock.elapsed >= clock.finish_at


def test_missing_turn_fails_at_deadline_without_another_gateway_read(live, pending):
    clock, _ = pending
    live.facts.turn_wait_seconds = 1.0
    live.gateway.run.reset_mock()
    result = live.facts.cut(HELP)
    assert clock.elapsed == live.facts.settle_seconds + live.facts.turn_wait_seconds
    assert result.status == "not_cut"
    assert result.evidence == {"reason": "could not check", "error": "ValueError"}
    live.gateway.run.assert_not_called()


def test_late_baseline_is_refused_even_if_the_load_log_lags(live):
    live.row.update(OPEN)
    live.policies.push(BOX, HELP.replacement_policy)
    live.facts.before_push(HELP)
    live.logs.extend([LOAD, STALE])
    live.row.update(SHORT)
    assert live.facts.cut(HELP).status == "not_cut"
    live.admin.counters.assert_not_called()


@pytest.mark.parametrize(
    "name,field",
    [
        ("job.json", "helper_id"),
        ("job.json", "picture_path"),
        ("summary.json", "sandbox"),
        ("summary.json", "job_id"),
        ("log-settle.json", "allow_lines"),
    ],
)
def test_finished_turn_still_needs_bound_settled_evidence(live, pending, name, field):
    clock, files = pending
    clock.finish = True
    files[name] = json.dumps(json.loads(files[name]) | {field: "wrong"}).encode()
    assert live.facts._before[BOX] == (OPEN, LOAD_MS - 10)
    assert live.facts.cut(HELP).status == "not_cut"
