"""CI verdict for one commit, read from GitHub's per-SHA check-runs.

A green verdict needs all of these:
- a push-event run exists for the SHA (unless --allow-no-push);
- every check-run GitHub holds for the SHA was read (no unread page);
- at least one check-run for every job of every workflow that runs on push to main.
  A workflow with a paths filter on push is required only when the push changed a
  file its filter matches. GitHub applies that filter to the whole pushed range
  (before...after), so the range comes from the push's own activity record. When the
  range or its files cannot be read, the workflow is required;
- every one of those check-runs completed with success, or skipped where the job's
  if: needs an event other than push (pull_request, workflow_dispatch).
A job without a name: line is matched by its job id, which is how GitHub names its
check-run.

Usage: python3 -I scripts/ci_verdict.py <sha> [--repo OWNER/NAME]
Offline test mode: set CI_VERDICT_FIXTURE to a JSON file holding
{"check_runs": [...], "push_runs": N, "changed_files": [...] or null, "total_count": N}.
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
# GitHub's compare API lists at most this many files; a full list may be cut short.
FILE_LIMIT = 300
# Activity types that move main forward without rewriting it. A force push is left out,
# so its range is unknown and every filtered workflow stays required.
PUSH_TYPES = ("push", "pr_merge", "merge_queue_merge")


class Job(NamedTuple):
    name: str
    paths: tuple | None  # the push paths filter of its workflow, or None if it always runs
    may_skip: bool  # its if: needs another event, so GitHub skips it on push


def push_paths(block, wf):
    """The patterns of a push paths filter, or None when the workflow always runs."""
    if re.search(r"^    paths-ignore:", block, flags=re.M):
        # Not modelled: treat the workflow as always running, so its jobs stay required.
        return None
    line = re.search(r"^    paths:(.*)$", block, flags=re.M)
    if not line:
        return None
    if line.group(1).strip():
        patterns = json.loads(line.group(1).strip())
    else:
        items = block[line.end() :].split("\n")
        patterns = []
        for item in items[1:]:
            if not (m := re.fullmatch(r"      - (.+)", item)):
                break
            patterns.append(m.group(1).strip().strip("\"'"))
    if not patterns or not all(isinstance(p, str) and p for p in patterns):
        raise SystemExit(f"ci_verdict: cannot read the push paths filter in {wf}")
    if any(p.startswith("!") for p in patterns):
        raise SystemExit(f"ci_verdict: negated paths are not supported in {wf}")
    return tuple(patterns)


def glob_regex(pattern):
    """GitHub filter glob: ** crosses folders, * and ? stay inside one folder."""
    out = []
    for piece in re.split(r"(\*\*|\*|\?)", pattern):
        out.append({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(piece, re.escape(piece)))
    return re.compile("".join(out))


def push_jobs():
    """Every job of every workflow that runs on push to main (scheduled-only ones excluded)."""
    jobs = []
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        head, found, body = wf.read_text().partition("\njobs:\n")
        # head loses its last newline to the partition, so add it back for the block match.
        push = re.search(r"^  push:[ \t]*\n((?:(?:    .*)?\n)*)", head + "\n", flags=re.M)
        if not found or not push:
            continue
        paths = push_paths(push.group(1), wf)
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
                jobs.append(Job(name, paths, may_skip))
                continue
            # The Python matrix uses an inline list of integers. Keep this CLI stdlib-only.
            shards = re.findall(r"^        shard: (\[.*\])$", block, flags=re.M)
            if len(shards) != 1 or not (indices := json.loads(shards[0])):
                raise SystemExit(f"ci_verdict: cannot expand shard names in {wf}")
            jobs.extend(
                Job(name.replace("${{ matrix.shard }}", str(n)), paths, may_skip) for n in indices
            )
    if not any(job.paths is None for job in jobs):
        raise SystemExit("ci_verdict: found no always-run jobs in the push workflows")
    return jobs


def expected_job_names():
    """Names of the jobs that must have a check-run on every push to main."""
    return [job.name for job in push_jobs() if job.paths is None]


def needed(job, changed_files):
    """Whether GitHub had to run this job for a push that changed these files."""
    if job.paths is None or changed_files is None:
        return True
    rules = [glob_regex(p) for p in job.paths]
    return any(rule.fullmatch(f) for f in changed_files for rule in rules)


def gh_json(args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if out.returncode != 0 or not out.stdout.strip():
        raise SystemExit(f"ci_verdict: gh {' '.join(args)} failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def changed(sha, repo):
    """Files the push that put this SHA on main changed, or None when not fully known.

    GitHub filters push paths over the whole pushed range, before...after, so a range
    that ends in a docs-only commit can still need a filtered job. The range comes from
    the push's own entry in the last 100 activity records of main.
    """
    activity = gh_json(["api", f"repos/{repo}/activity?ref=refs/heads/main&per_page=100"])
    hits = [entry for entry in activity if entry.get("after") == sha]
    if len(hits) != 1 or hits[0].get("activity_type") not in PUSH_TYPES:
        return None
    before = hits[0].get("before") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", before) or not before.strip("0"):
        return None
    diff = gh_json(["api", f"repos/{repo}/compare/{before}...{sha}"])
    if diff.get("status") != "ahead":
        return None
    files = []
    for item in diff.get("files", []):
        # A renamed file changed both paths, so a filter on either one matches.
        files.extend(p for p in (item.get("previous_filename"), item["filename"]) if p)
    return None if len(diff.get("files", [])) >= FILE_LIMIT else files


def load(sha, repo):
    fixture = os.environ.get("CI_VERDICT_FIXTURE")
    if fixture:
        data = json.loads(Path(fixture).read_text())
        runs = data["check_runs"]
        return runs, data.get("total_count", len(runs)), data["push_runs"], data["changed_files"]
    page = gh_json(["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"])
    pushes = gh_json(
        ["run", "list", "--repo", repo, "--commit", sha, "--event", "push", "--json", "databaseId"]
    )
    return page["check_runs"], page["total_count"], len(pushes), changed(sha, repo)


def verdict(check_runs, push_runs, jobs, changed_files=None, allow_no_push=False, total=None):
    problems = []
    if push_runs < 1 and not allow_no_push:
        problems.append("no push-event run exists for this SHA")
    if total is not None and total > len(check_runs):
        problems.append(f"read only {len(check_runs)} of {total} check-runs")
    by_name = {}
    for run in check_runs:
        by_name.setdefault(run["name"], []).append(run)
    for job in jobs:
        runs = by_name.get(job.name, [])
        if not runs:
            if needed(job, changed_files):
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
    check_runs, total, push_runs, changed_files = load(args.sha, args.repo)
    problems = verdict(check_runs, push_runs, jobs, changed_files, args.allow_no_push, total)
    if problems:
        print(f"ci_verdict: RED for {args.sha[:12]}", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    required = sum(needed(job, changed_files) for job in jobs)
    print(
        f"ci_verdict: GREEN for {args.sha[:12]}: {required} jobs required and checked, "
        f"{len(jobs) - required} path-filtered jobs not needed, {push_runs} push run(s)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
