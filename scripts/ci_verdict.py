"""CI verdict for one commit, read from GitHub's per-SHA check-runs.

A green verdict needs all of these:
- a push-event run exists for the SHA (unless --allow-no-push);
- at least one check-run for every job of every workflow that runs on push to main,
  except jobs of a workflow with a paths filter on push, which may not run for a
  commit: those are checked only when they ran;
- every one of those check-runs completed with success, or skipped where the job's
  if: needs an event other than push (pull_request, workflow_dispatch).
A job without a name: line is matched by its job id, which is how GitHub names its
check-run.

Usage: python3 -I scripts/ci_verdict.py <sha> [--repo OWNER/NAME]
Offline test mode: set CI_VERDICT_FIXTURE to a JSON file holding
{"check_runs": [...], "push_runs": N}.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
EVENT_GATE = re.compile(r"github\.event_name\s*==\s*'([a-z_]+)'")


class Job(NamedTuple):
    name: str
    optional: bool  # its workflow has a paths filter on push, so it may not run
    may_skip: bool  # its if: needs another event, so GitHub skips it on push


def push_jobs():
    """Every job of every workflow that runs on push to main (scheduled-only ones excluded)."""
    jobs = []
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        head, found, body = wf.read_text().partition("\njobs:\n")
        # head loses its last newline to the partition, so add it back for the block match.
        push = re.search(r"^  push:[ \t]*\n((?:(?:    .*)?\n)*)", head + "\n", flags=re.M)
        if not found or not push:
            continue
        optional = re.search(r"^    paths(-ignore)?:", push.group(1), flags=re.M) is not None
        heads = list(re.finditer(r"^  ([A-Za-z0-9_-]+):[ \t]*$", body, flags=re.M))
        if not heads:
            raise SystemExit(f"ci_verdict: found no jobs in {wf}")
        for i, job in enumerate(heads):
            block = body[job.end() : heads[i + 1].start() if i + 1 < len(heads) else len(body)]
            named = re.search(r"^    name: (.+)$", block, flags=re.M)
            name = named.group(1).strip() if named else job.group(1)
            gate = re.search(r"^    if: (.+)$", block, flags=re.M)
            events = EVENT_GATE.findall(gate.group(1)) if gate else []
            may_skip = bool(events) and "push" not in events
            if "${{ matrix.shard }}" not in name:
                jobs.append(Job(name, optional, may_skip))
                continue
            # The Python matrix uses an inline list of integers. Keep this CLI stdlib-only.
            shards = re.findall(r"^        shard: (\[.*\])$", block, flags=re.M)
            if len(shards) != 1 or not (indices := json.loads(shards[0])):
                raise SystemExit(f"ci_verdict: cannot expand shard names in {wf}")
            jobs.extend(
                Job(name.replace("${{ matrix.shard }}", str(n)), optional, may_skip)
                for n in indices
            )
    if not any(not job.optional for job in jobs):
        raise SystemExit("ci_verdict: found no required jobs in the push workflows")
    return jobs


def expected_job_names():
    """Names of the jobs that must have a check-run on every push to main."""
    return [job.name for job in push_jobs() if not job.optional]


def gh_json(args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if out.returncode != 0 or not out.stdout.strip():
        raise SystemExit(f"ci_verdict: gh {' '.join(args)} failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def load(sha, repo):
    fixture = os.environ.get("CI_VERDICT_FIXTURE")
    if fixture:
        data = json.loads(Path(fixture).read_text())
        return data["check_runs"], data["push_runs"]
    runs = gh_json(["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"])
    pushes = gh_json(
        ["run", "list", "--repo", repo, "--commit", sha, "--event", "push", "--json", "databaseId"]
    )
    return runs["check_runs"], len(pushes)


def verdict(check_runs, push_runs, jobs, allow_no_push=False):
    problems = []
    if push_runs < 1 and not allow_no_push:
        problems.append("no push-event run exists for this SHA")
    by_name = {}
    for run in check_runs:
        by_name.setdefault(run["name"], []).append(run)
    for job in jobs:
        runs = by_name.get(job.name, [])
        if not runs:
            if not job.optional:
                problems.append(f"missing job: {job.name}")
            continue
        for run in runs:
            if run.get("status") != "completed":
                problems.append(f"not finished: {job.name} ({run.get('status')})")
            elif run.get("conclusion") == "skipped" and job.may_skip:
                continue
            elif run.get("conclusion") != "success":
                problems.append(f"not green: {job.name} ({run.get('conclusion')})")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("sha")
    parser.add_argument("--repo", default="StephenSook/say-uncheese")
    parser.add_argument("--allow-no-push", action="store_true")
    args = parser.parse_args(argv)
    jobs = push_jobs()
    check_runs, push_runs = load(args.sha, args.repo)
    problems = verdict(check_runs, push_runs, jobs, args.allow_no_push)
    if problems:
        print(f"ci_verdict: RED for {args.sha[:12]}", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    names = {run["name"] for run in check_runs}
    required = sum(not job.optional for job in jobs)
    ran = sum(job.optional and job.name in names for job in jobs)
    print(
        f"ci_verdict: GREEN for {args.sha[:12]}: {required} required jobs checked, "
        f"{ran} of {len(jobs) - required} path-filtered jobs ran, {push_runs} push run(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
