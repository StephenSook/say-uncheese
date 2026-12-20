"""Replay a withdrawal before the card turn has saved its evidence."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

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


def test_a_helper_that_goes_on_after_the_cut_is_stopped(live, pending):
    # A live helper was approved 2 s before the take-back, so its rule never loaded. Its access
    # tool waited 300 s for that rule, and the receipt gave up after 120 s (2026-12-20).
    clock, _ = pending
    live.facts.clock = lambda: clock.elapsed
    live.facts.turn_grace_seconds = 3.0

    def stop(helper):
        assert helper == HELPER and clock.elapsed >= 3.0
        clock.finish, clock.finish_at = True, clock.elapsed + 1.0

    live.facts.stop_turn = Mock(side_effect=stop)
    assert live.facts.cut(HELP).status == "cut"
    live.facts.stop_turn.assert_called_once()
    assert 4.0 <= clock.elapsed < 5.0


def test_helpers_share_one_grace_period(live, pending, tmp_path):
    # They all lost the picture at the same moment, so one deadline stops all that still run.
    clock, _ = pending
    other = replace(HELP, helper_id="helper-2")
    for name in ("helper-2", "helper-3"):
        live.facts.attempts[name] = tmp_path / name
        live.facts.attempts[name].mkdir()
    (tmp_path / "helper-3" / "summary.json").write_text("{}")
    live.facts.clock = lambda: clock.elapsed
    live.facts.turn_grace_seconds = 3.0
    live.facts.turn_wait_seconds = 4.0
    stopped = []

    def stop(helper):
        stopped.append((helper, clock.elapsed))
        if helper == HELPER:
            raise OSError

    live.facts.stop_turn = stop
    settle = live.facts.settle_seconds
    assert live.facts.cut(HELP).status == "not_cut"
    assert stopped == [(HELPER, settle + 3.0), ("helper-2", settle + 3.0)]
    # The next one gets no second wait, also when an earlier stop did not arrive.
    stopped.clear()
    second = clock.elapsed + settle
    live.facts.cut(other)
    assert ("helper-2", second) in stopped


def test_a_stop_that_fails_still_waits_for_the_turn(live, pending):
    clock, _ = pending
    live.facts.clock = lambda: clock.elapsed
    live.facts.turn_grace_seconds = 1.0
    live.facts.stop_turn = Mock(side_effect=OSError)
    clock.finish, clock.finish_at = True, 5.0
    assert live.facts.cut(HELP).status == "cut"


def test_a_turn_that_ends_in_time_is_never_stopped(live, pending):
    clock, _ = pending
    live.facts.clock = lambda: clock.elapsed
    live.facts.stop_turn = Mock()
    clock.finish, clock.finish_at = True, 8.0
    assert live.facts.cut(HELP).status == "cut"
    live.facts.stop_turn.assert_not_called()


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
