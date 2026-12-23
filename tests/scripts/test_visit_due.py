"""Check when the daily whole visit is due, on run and job lists held in memory."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from scripts import visit_due

NOW = datetime(2026, 12, 23, 15, tzinfo=UTC)
DAY = timedelta(hours=22)


def run(run_id, hours_ago):
    return {"id": run_id, "created_at": (NOW - timedelta(hours=hours_ago)).isoformat()}


def job(name, conclusion, hours_ago=None):
    started = None if hours_ago is None else (NOW - timedelta(hours=hours_ago)).isoformat()
    return {"name": name, "conclusion": conclusion, "started_at": started}


PROBE = "live-probe (every public host)"
VISIT = "live-visit (one whole visit, once a day)"


def due(runs, jobs, this_run=0):
    tries = visit_due.visit_tries(runs, lambda run_id: jobs[run_id], this_run)
    return visit_due.verdict(tries, NOW, DAY)


def test_no_visit_ever_tried_is_due():
    runs = [run(1, 3), run(2, 9)]
    jobs = {1: [job(PROBE, "success", 3), job(VISIT, "skipped")], 2: [job(PROBE, "success", 9)]}
    assert due(runs, jobs) == (True, "no visit tried in the last 22 h")


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "timed_out"])
def test_a_recent_try_of_any_outcome_is_not_due(conclusion):
    # A failed visit counts as tried, so a broken workshop goes red once a day.
    runs = [run(1, 5)]
    jobs = {1: [job(PROBE, "success", 5), job(VISIT, conclusion, 5)]}
    assert due(runs, jobs) == (False, "a visit was tried 5.0 h ago")


def busy_job(busy_step_conclusion, hours_ago):
    body = job(VISIT, "success", hours_ago)
    body["steps"] = [
        {"name": "Run one visit from picture to take-back", "conclusion": "success"},
        {"name": visit_due.BUSY_STEP, "conclusion": busy_step_conclusion},
    ]
    return body


def test_a_busy_skip_is_not_a_try():
    # The canary found the workshop in use and made no visit, so the next probe run visits.
    runs = [run(1, 2)]
    jobs = {1: [job(PROBE, "success", 2), busy_job("success", 2)]}
    assert due(runs, jobs) == (True, "no visit tried in the last 22 h")


def test_a_visit_whose_busy_step_was_skipped_is_a_try():
    runs = [run(1, 2)]
    jobs = {1: [busy_job("skipped", 2)]}
    assert due(runs, jobs) == (False, "a visit was tried 2.0 h ago")


def test_a_busy_skip_does_not_hide_an_earlier_try():
    runs = [run(1, 2), run(2, 6)]
    jobs = {1: [busy_job("success", 2)], 2: [job(VISIT, "failure", 6)]}
    assert due(runs, jobs) == (False, "a visit was tried 6.0 h ago")


def test_unreadable_steps_fail():
    body = job(VISIT, "success", 2)
    body["steps"] = ["not a step"]
    with pytest.raises(ValueError):
        due([run(1, 2)], {1: [body]})


def test_a_try_older_than_the_window_is_due():
    runs = [run(1, 23)]
    jobs = {1: [job(VISIT, "success", 23)]}
    assert due(runs, jobs)[0] is True


def test_a_waiting_visit_counts_from_its_run():
    runs = [run(1, 2)]
    jobs = {1: [job(VISIT, None)]}
    assert due(runs, jobs) == (False, "a visit was tried 2.0 h ago")


def test_the_current_run_is_not_read():
    def jobs_of(run_id):
        raise AssertionError("the current run must not be read")

    tries = visit_due.visit_tries([run(7, 0)], jobs_of, this_run=7)
    assert visit_due.verdict(tries, NOW, DAY)[0] is True


def test_the_newest_try_wins():
    runs = [run(1, 21), run(2, 4)]
    jobs = {1: [job(VISIT, "success", 21)], 2: [job(VISIT, "failure", 4)]}
    assert due(runs, jobs) == (False, "a visit was tried 4.0 h ago")


@pytest.mark.parametrize(
    ("runs", "jobs"),
    [
        (None, {}),
        ([{"id": "1", "created_at": NOW.isoformat()}], {}),
        ([run(1, 1)], {1: None}),
        ([run(1, 1)], {1: [{"name": None}]}),
        ([run(1, 1)], {1: [{"name": VISIT, "conclusion": "success", "started_at": "today"}]}),
        ([run(1, 1)], {1: [job(VISIT, "success", 1) | {"started_at": "2026-12-23T14:00:00"}]}),
    ],
)
def test_an_unreadable_history_fails(runs, jobs):
    with pytest.raises((ValueError, KeyError, TypeError)):
        due(runs, jobs)


def test_a_read_failure_exits_red_and_writes_no_answer(monkeypatch, tmp_path, capsys):
    def broken(url, token, timeout=20):
        raise OSError("down")

    monkeypatch.setattr(visit_due, "read", broken)
    out = tmp_path / "out"
    assert visit_due.main(["--window-hours", "22", "--output", str(out)]) == 1
    assert "FAIL could not read the visit history" in capsys.readouterr().out
    assert not out.exists()


def test_the_answer_is_written_for_the_next_job(monkeypatch, tmp_path):
    pages = {
        "runs": {"total_count": 1, "workflow_runs": [{"id": 5, "created_at": NOW.isoformat()}]},
        "jobs": {"jobs": [job(VISIT, "skipped")]},
    }
    monkeypatch.setattr(
        visit_due,
        "read",
        lambda url, token, timeout=20: pages["jobs" if "/jobs" in url else "runs"],
    )
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    out = tmp_path / "out"
    assert visit_due.main(["--window-hours", "22", "--output", str(out)]) == 0
    assert out.read_text() == "due=true\n"


def test_the_token_is_sent_only_as_a_header(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"{}"

    class Opener:
        def open(self, request, timeout):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            return Response()

    monkeypatch.setattr(visit_due, "build_opener", lambda *handlers: Opener())
    visit_due.read("https://api.github.com/x", "abc")
    assert seen == {"url": "https://api.github.com/x", "auth": "Bearer abc"}


def test_the_workflow_asks_before_each_visit():
    workflow = yaml.load(
        Path(".github/workflows/live-probe.yml").read_text(), Loader=yaml.BaseLoader
    )
    plan = workflow["jobs"]["visit-due"]
    assert plan["needs"] == "probe"
    assert plan["if"] == "needs.probe.outputs.active == 'true'"
    assert plan["permissions"] == {"actions": "read"}
    assert plan["outputs"] == {"due": "${{ steps.due.outputs.due }}"}
    (step,) = [s for s in plan["steps"] if s.get("id") == "due"]
    assert step["run"].strip() == (
        'python3 -I scripts/visit_due.py --window-hours 22 --output "$GITHUB_OUTPUT"'
    )
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    visit = workflow["jobs"]["visit"]
    assert visit["needs"] == ["probe", "visit-due"]
    # A visit asked for by hand still runs when the history lookup fails. A scheduled visit
    # needs the lookup to say it is due, so a failed lookup makes no visit.
    assert visit["if"] == (
        "${{ !cancelled() && needs.probe.result == 'success' && "
        "needs.probe.outputs.active == 'true' && "
        "(needs.visit-due.outputs.due == 'true' || inputs.visit == 'yes') }}"
    )
    # A busy workshop is marked by its own step, which visit_due.py does not count as a try.
    (visit_step,) = [s for s in visit["steps"] if s.get("id") == "visit"]
    assert 'echo "busy=true" >> "$GITHUB_OUTPUT"' in visit_step["run"]
    (busy,) = [s for s in visit["steps"] if s.get("name") == visit_due.BUSY_STEP]
    assert busy["if"] == "steps.visit.outputs.busy == 'true'"
    # Only the job that reads the run history gets more than read access to the code.
    assert workflow["permissions"] == {"contents": "read"}
    others = [name for name, body in workflow["jobs"].items() if "permissions" in body]
    assert others == ["visit-due"]
