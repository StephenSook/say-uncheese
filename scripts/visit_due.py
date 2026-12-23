"""Say whether the daily whole visit is due: no visit was tried in the last window.

GitHub can delay a schedule by hours or drop it. The visit's own daily cron never fired
in its first two days, so the visit cannot wait for one fixed schedule. Instead, every
probe run asks the run history when the last visit was tried. A visit that failed still
counts as tried, so a broken workshop goes red once a day, not on every probe run.
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from urllib.request import ProxyHandler, Request, build_opener

API = "https://api.github.com/repos/"
WORKFLOW = "live-probe.yml"
VISIT_JOB = "live-visit"
# A job that never started has no start time and was not a try.
NOT_TRIED = {"skipped"}
# The visit job runs this step only when the canary found the workshop in use and made
# no visit. That job was not a try, so the next probe run visits again.
BUSY_STEP = "Busy, so no visit was made"


def read(url, token, timeout=20):
    headers = {"User-Agent": "say-uncheese-live-probe", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(url, headers=headers)
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.loads(response.read())


def _time(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("time without an offset")
    return moment


def visit_tries(runs, jobs_of, this_run):
    """Yield the start time of every tried visit job in the given runs."""
    if not isinstance(runs, list):
        raise ValueError("unreadable run list")
    for run in runs:
        run_id = run["id"]
        if not isinstance(run_id, int):
            raise ValueError("unreadable run list")
        if run_id == this_run:
            continue
        jobs = jobs_of(run_id)
        if not isinstance(jobs, list):
            raise ValueError("unreadable job list")
        for job in jobs:
            name = job["name"]
            if not isinstance(name, str):
                raise ValueError("unreadable job list")
            if not name.startswith(VISIT_JOB) or job.get("conclusion") in NOT_TRIED:
                continue
            steps = job.get("steps") or []
            if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
                raise ValueError("unreadable job list")
            if any(s.get("name") == BUSY_STEP and s.get("conclusion") == "success" for s in steps):
                continue
            started = job.get("started_at")
            if not started:
                # Queued or waiting: a try that has not started yet still counts.
                yield _time(run["created_at"])
            else:
                yield _time(started)


def verdict(tries, now, window):
    """Return (due, message) from the start times of earlier visit tries."""
    recent = [moment for moment in tries if now - moment < window]
    if recent:
        age = (now - max(recent)).total_seconds() / 3600
        return False, f"a visit was tried {age:.1f} h ago"
    return True, f"no visit tried in the last {window.total_seconds() / 3600:.0f} h"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--window-hours", type=float, required=True)
    parser.add_argument("--output", help="append due=true or due=false to this file")
    args = parser.parse_args(argv)
    if not 1 <= args.window_hours <= 48:
        parser.error("--window-hours must be between 1 and 48")
    repo = os.environ.get("GITHUB_REPOSITORY", "StephenSook/say-uncheese")
    token = os.environ.get("GH_TOKEN", "")
    this_run = int(os.environ.get("GITHUB_RUN_ID") or 0)
    now = datetime.now(UTC)
    window = timedelta(hours=args.window_hours)
    # Read one hour past the window so a run created just before it is still seen.
    since = (now - window - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs_url = f"{API}{repo}/actions/workflows/{WORKFLOW}/runs?per_page=100&created=%3E%3D{since}"
    try:
        data = read(runs_url, token)
        runs = data["workflow_runs"] if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get("total_count", 0) > 100:
            raise ValueError("more runs than one page")

        def jobs_of(run_id):
            page = read(f"{API}{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100", token)
            return page.get("jobs") if isinstance(page, dict) else None

        due, message = verdict(visit_tries(runs, jobs_of, this_run), now, window)
    except (OSError, ValueError, KeyError, TypeError, HTTPException) as exc:
        print(f"FAIL could not read the visit history: {type(exc).__name__}")
        return 1
    print(("DUE " if due else "NOT DUE ") + message)
    if args.output:
        with open(args.output, "a") as out:
            out.write(f"due={'true' if due else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
