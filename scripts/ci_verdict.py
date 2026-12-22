"""CI verdict for one commit, read from GitHub's per-SHA check-runs.

A green verdict needs all of these:
- a push-event run of the ci workflow exists for the SHA (unless --allow-no-push);
- at least one check-run for every job defined in .github/workflows/ci.yml;
- every one of those check-runs completed with success, or skipped where the job
  only runs on pull requests.

Usage: python3 -I scripts/ci_verdict.py <sha> [--repo OWNER/NAME]
Offline test mode: set CI_VERDICT_FIXTURE to a JSON file holding
{"check_runs": [...], "push_runs": N}.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PR_ONLY_JOBS = {'pr body (no "Generated with" lines)'}


def expected_job_names():
    """Job names from every workflow that runs on push to main (scheduled ones excluded)."""
    import re

    names = []
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = wf.read_text()
        if "\n  push:" not in text.split("\njobs:\n", 1)[0]:
            continue
        jobs = text.split("\njobs:\n", 1)[1]
        for name in re.findall(r"^    name: (.+)$", jobs, flags=re.M):
            name = name.strip()
            if "${{ matrix.shard }}" not in name:
                names.append(name)
                continue
            # The Python matrix uses an inline list of integers. Keep this CLI stdlib-only.
            shards = re.findall(r"^        shard: (\[.*\])$", jobs, flags=re.M)
            if len(shards) != 1 or not (indices := json.loads(shards[0])):
                raise SystemExit(f"ci_verdict: cannot expand shard names in {wf}")
            names.extend(name.replace("${{ matrix.shard }}", str(i)) for i in indices)
    if not names:
        raise SystemExit("ci_verdict: found no job names in the push workflows")
    return names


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


def verdict(check_runs, push_runs, expected, allow_no_push=False):
    problems = []
    if push_runs < 1 and not allow_no_push:
        problems.append("no push-event run exists for this SHA")
    by_name = {}
    for run in check_runs:
        by_name.setdefault(run["name"], []).append(run)
    for name in expected:
        runs = by_name.get(name, [])
        if not runs:
            problems.append(f"missing job: {name}")
            continue
        for run in runs:
            if run.get("status") != "completed":
                problems.append(f"not finished: {name} ({run.get('status')})")
            elif run.get("conclusion") == "skipped" and name in PR_ONLY_JOBS:
                continue
            elif run.get("conclusion") != "success":
                problems.append(f"not green: {name} ({run.get('conclusion')})")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("sha")
    parser.add_argument("--repo", default="StephenSook/say-uncheese")
    parser.add_argument("--allow-no-push", action="store_true")
    args = parser.parse_args(argv)
    expected = expected_job_names()
    check_runs, push_runs = load(args.sha, args.repo)
    problems = verdict(check_runs, push_runs, expected, args.allow_no_push)
    if problems:
        print(f"ci_verdict: RED for {args.sha[:12]}", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(
        f"ci_verdict: GREEN for {args.sha[:12]}: "
        f"{len(expected)} jobs checked, {push_runs} push run(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
