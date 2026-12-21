"""In a core scene run, the cut is saved only after the scene's background download ended.

The scene verifier needs the background transfer to end before the broker saves the cut
(eval/core_scene.py, "cut saved before background completion"). Without a wait, that order
depends on timing, and 2 of about 23 live runs on 2026-12-21 failed it.
"""

import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.workshop import live_facts
from tests.evidence.test_facts import OPEN, SHORT, STALE
from tests.workshop import test_live_facts as replay
from tests.workshop.test_live_facts import HELP, push

live = replay.live


@pytest.fixture
def clock(live, monkeypatch):
    state = SimpleNamespace(elapsed=0.0)

    def sleep(seconds):
        state.elapsed += seconds

    monkeypatch.setattr(live_facts, "time", SimpleNamespace(sleep=sleep))
    live.facts.clock = lambda: state.elapsed
    live.row.update(OPEN)
    push(live)
    live.row.update(SHORT)
    live.logs.append(STALE)
    return state


def test_a_scene_cut_waits_until_the_background_is_done(live, clock):
    live.facts.core_scene_background = True
    live.facts.scene_background_done = lambda: clock.elapsed >= 3.0
    result = live.facts.cut(HELP)
    assert result.status == "cut"
    assert result.evidence["core_scene_background"] is True
    assert clock.elapsed >= 3.0


def test_a_scene_cut_stops_waiting_at_the_bound(live, clock):
    # A missing marker never blocks the take-back. The verifier still checks the real times.
    live.facts.core_scene_background = True
    live.facts.scene_background_done = lambda: False
    live.facts.scene_background_wait_seconds = 2.0
    assert live.facts.cut(HELP).status == "cut"
    assert clock.elapsed == pytest.approx(live.facts.settle_seconds + 2.0)


def test_the_wait_never_sleeps_past_its_bound(live, clock):
    live.facts.core_scene_background = True
    live.facts.scene_background_done = lambda: False
    live.facts.scene_background_wait_seconds = 0.1
    live.facts.cut(HELP)
    assert clock.elapsed == pytest.approx(live.facts.settle_seconds + 0.1)


def test_helpers_share_one_scene_wait(live, clock, tmp_path):
    # Three helpers with a missing marker must not wait three times: the take-back has a
    # fixed time limit (eval/run_core_scene.py TAKEBACK_SECONDS).
    live.facts.core_scene_background = True
    live.facts.scene_background_done = lambda: False
    live.facts.scene_background_wait_seconds = 2.0
    live.facts.cut(HELP)
    first = clock.elapsed
    other = replace(HELP, helper_id="helper-2")
    live.facts.attempts["helper-2"] = tmp_path / "helper-2"
    live.facts.attempts["helper-2"].mkdir()
    live.facts.cut(other)
    assert clock.elapsed == pytest.approx(first + live.facts.settle_seconds)


def test_a_cut_outside_the_scene_never_waits(live, clock):
    done = Mock(return_value=False)
    live.facts.scene_background_done = done
    assert live.facts.cut(HELP).status == "cut"
    done.assert_not_called()
    assert clock.elapsed == live.facts.settle_seconds


def test_the_marker_counts_only_as_our_own_regular_file(tmp_path, monkeypatch):
    marker = tmp_path / live_facts.SCENE_BACKGROUND_DONE
    assert not live_facts.background_done(marker)
    marker.mkdir()
    assert not live_facts.background_done(marker)
    marker.rmdir()
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    marker.symlink_to(target)
    assert not live_facts.background_done(marker)
    marker.unlink()
    marker.write_bytes(b"")
    assert live_facts.background_done(marker)
    real = os.lstat
    monkeypatch.setattr(
        os, "lstat", lambda p: os.stat_result((*real(p)[:4], real(p).st_uid + 1, *real(p)[5:]))
    )
    assert not live_facts.background_done(marker)
