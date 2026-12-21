"""Check the freshness verdict on run lists held in memory."""

from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead

import pytest

from scripts import check_probe_fresh as fresh

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def run(created, status="completed", conclusion="success"):
    return {"created_at": created.isoformat(), "status": status, "conclusion": conclusion}


@pytest.mark.parametrize(
    ("runs", "ok", "message"),
    [
        ([], False, "no scheduled runs"),
        ([run(NOW - timedelta(minutes=900))], False, "900 min old"),
        ([run(NOW - timedelta(minutes=20), conclusion="failure")], False, "ended failure"),
        ([run(NOW - timedelta(minutes=5), status="in_progress")], False, "no finished"),
        (
            [run(NOW - timedelta(minutes=5), "in_progress"), run(NOW - timedelta(minutes=35))],
            True,
            "passed",
        ),
        ([{"created_at": "yesterday"}], False, "unreadable"),
        # A newest failure with no status must not hide behind an older success.
        (
            [
                {"created_at": (NOW - timedelta(minutes=5)).isoformat(), "conclusion": "failure"},
                run(NOW - timedelta(minutes=35)),
            ],
            False,
            "unreadable",
        ),
        ([{"created_at": "2026-12-20T23:55:00", "status": "completed"}], False, "unreadable"),
        # A newer failure written with another offset still counts as newer.
        (
            [
                run(NOW - timedelta(minutes=40)),
                {
                    "created_at": "2026-12-20T19:30:00-05:00",
                    "status": "completed",
                    "conclusion": "failure",
                },
            ],
            False,
            "ended failure",
        ),
    ],
)
def test_freshness(runs, ok, message):
    got, text = fresh.verdict({"workflow_runs": runs}, 780, NOW)
    assert got is ok
    assert message in text


def test_freshness_needs_a_run_list():
    assert fresh.verdict({"message": "Not Found"}, 780, NOW) == (False, "no scheduled runs")


@pytest.mark.parametrize("error", [OSError("down"), ValueError("bad json"), IncompleteRead(b"")])
def test_a_failed_fetch_fails_and_never_says_pass(monkeypatch, capsys, error):
    def broken():
        raise error

    monkeypatch.setattr(fresh, "read_runs", broken)
    assert fresh.main(["--max-age-min", "780"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL could not read the run list") and "PASS" not in out
