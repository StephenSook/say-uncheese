"""No history of late log lines may give a verdict that its true times do not support."""

import random

import pytest

from tests.evidence.histories import Event, judge, random_history, truth


def test_the_truth_itself():
    load, stale, deny = Event("load", 0), Event("stale", 10), Event("deny", 40)
    assert truth([load, stale, deny], 30) == (True, True)
    assert truth([load, stale, deny], 9) == (False, True)
    assert truth([load, stale, Event("stale", 20), Event("get", 50), deny], 30) == (False, False)
    assert truth([load, Event("stale", -1), Event("deny", -1)], 30) == (False, False)


@pytest.mark.parametrize("seed,max_late", [(1, 20), (2, 20), (3, 6), (4, 45)])
def test_no_verdict_without_the_facts(tmp_path, seed, max_late):
    """The pull request of this rule names a longer search. This keeps a sample of it."""
    rnd = random.Random(seed)
    proven = 0
    for _ in range(1500):
        events, end = random_history(rnd, max_late)
        cut, fetch = judge(tmp_path, events, end)
        was_cut, was_denied = truth(events, end)
        shown = sorted(events, key=lambda e: e.at), end
        assert cut != "cut" or was_cut, shown
        assert fetch != "denied" or was_denied, shown
        proven += (cut == "cut") + (fetch == "denied")
    assert proven > 150  # The reader must still prove things.


@pytest.mark.parametrize(
    "events,end",
    [
        (
            [
                Event("stale", -18, 15),
                Event("stale", -3, 7),
                Event("deny", -3, 6),
                Event("deny", -2, 6),
                Event("load", 0, 2),
            ],
            60,
        ),
        ([Event("load", 0), Event("stale", 10), Event("stale", 28, 6), Event("next", 30)], 29),
        ([Event("load", 0), Event("stale", 7), Event("stale", 12, 7), Event("next", 12)], 34),
        (
            [
                Event("load", 0, 1),
                Event("get", 1, 6),
                Event("stale", 1, 6),
                Event("stale", 20),
                Event("deny", 40),
            ],
            30,
        ),
        ([Event("load", 0, 41), Event("stale", 22), Event("stale", 55)], 60),
        ([Event("stale", -10, 19), Event("load", 0), Event("stale", 10, 4), Event("next", 12)], 9),
        ([Event("load", 0), Event("mute", 7, 2)], 57),
        ([Event("stale", -10, 40), Event("load", 0), Event("bare", 30, None)], 40),
        (
            [
                Event("again", -6, 5),
                Event("load", 0, 6),
                Event("again", 20),
                Event("stale", 30),
                Event("deny", 40),
            ],
            80,
        ),
    ],
    ids=[
        "all-before-load",
        "denial-at-next-load",
        "tie-at-next-load",
        "at-load",
        "late-load-line",
        "line-before-record",
        "record-without-words",
        "line-beside-another-record",
        "same-policy-three-times",
    ],
)
def test_histories_found_in_review(tmp_path, events, end):
    cut, fetch = judge(tmp_path, events, end)
    assert cut == "not_cut" and fetch != "denied"


@pytest.mark.parametrize("load_late", [0, 1, 2, 5, 6])
@pytest.mark.parametrize("denial_late", [0, 1, 2, 6, 20])
def test_a_normal_cut_is_proven(tmp_path, load_late, denial_late):
    """The denial of a real cut came 6 to 40 ms after the load, the end 50 ms or more later."""
    for at in range(load_late + 1, 41):
        events = [
            Event("stale", -900),
            Event("get", -800, denial_late),
            Event("load", 0, load_late),
            Event("stale", at, denial_late),
            Event("deny", at + 400, denial_late),
        ]
        assert judge(tmp_path, events, at + 50) == ("cut", "denied"), events


def test_a_line_without_its_record_proves_nothing(tmp_path):
    """The line says when it was written. The event may be older than the load."""
    from services.evidence.collector import collect

    events = [Event("load", 0), Event("stale", -30, 40), Event("deny", -20, 45)]
    assert judge(tmp_path, events, 60) == ("not_cut", "could_not_check")
    alone = [r for r in collect(tmp_path) if r.get("unjoined_reason") == "line_without_record"]
    assert {r["time_ms"] - min(r["time_ms"] for r in alone) for r in alone} == {0, 15}
