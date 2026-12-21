"""Fail when the scheduled live probe has stopped running or its newest finished run failed.

GitHub can delay a schedule by hours or drop it. A probe that stopped running sends no
failure email, so this check reads the run list itself. It is the local machine's way of
noticing that the GitHub half of the watch went quiet.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from http.client import HTTPException
from urllib.request import ProxyHandler, Request, build_opener

RUNS = (
    "https://api.github.com/repos/StephenSook/say-uncheese/actions/workflows/"
    "live-probe.yml/runs?event=schedule&per_page=10"
)


def read_runs(url=RUNS, timeout=20):
    request = Request(url, headers={"User-Agent": "say-uncheese-live-probe"})
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.loads(response.read())


def verdict(data, max_age_min, now):
    """Return (ok, message) from the GitHub run list."""
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list) or not runs:
        return False, "no scheduled runs"
    rows = []
    for run in runs:
        # Every record must be whole. A record that is not cannot be skipped: it may be
        # the newest failure.
        try:
            created = datetime.fromisoformat(run["created_at"])
            status = run["status"]
        except (KeyError, TypeError, ValueError):
            return False, "unreadable run list"
        if created.tzinfo is None or not isinstance(status, str):
            return False, "unreadable run list"
        rows.append((created, status, run.get("conclusion")))
    newest = max(created for created, _, _ in rows)
    age = (now - newest).total_seconds() / 60
    if age > max_age_min:
        return False, f"newest scheduled run is {age:.0f} min old"
    finished = [row for row in rows if row[1] == "completed"]
    if not finished:
        return False, "no finished scheduled run"
    _, _, conclusion = max(finished, key=lambda row: row[0])
    if conclusion != "success":
        return False, f"newest finished run ended {conclusion}"
    return True, f"newest scheduled run {age:.0f} min old, last finished run passed"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-age-min", type=float, required=True)
    args = parser.parse_args(argv)
    try:
        data = read_runs()
    except (OSError, ValueError, HTTPException) as exc:
        print(f"FAIL could not read the run list: {type(exc).__name__}")
        return 1
    ok, message = verdict(data, args.max_age_min, datetime.now(UTC))
    print(("PASS " if ok else "FAIL ") + message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
