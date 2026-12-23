"""ci_verdict goes red on every false-green shape and green only on a complete run."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci_verdict.py"
sys.path.insert(0, str(ROOT / "scripts"))
import ci_verdict  # noqa: E402

JOBS = ci_verdict.push_jobs()
EXPECTED = ci_verdict.expected_job_names()
SKIPPED_ON_PUSH = {job.name for job in JOBS if job.may_skip}


def runs(overrides=None, drop=None):
    result = []
    for name in EXPECTED:
        if name == drop:
            continue
        conclusion = "skipped" if name in SKIPPED_ON_PUSH else "success"
        result.append({"name": name, "status": "completed", "conclusion": conclusion})
    for name, conclusion in (overrides or {}).items():
        for r in result:
            if r["name"] == name:
                r["conclusion"] = conclusion
    return result


def run_cli(tmp_path, check_runs, push_runs, changed_files=()):
    fixture = tmp_path / "fixture.json"
    data = {"check_runs": check_runs, "push_runs": push_runs, "changed_files": changed_files}
    fixture.write_text(json.dumps(data))
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "deadbeefcafe"],
        env={"CI_VERDICT_FIXTURE": str(fixture), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_reads_at_least_five_jobs_from_ci_yml():
    assert len(EXPECTED) >= 5


def test_green_when_every_job_succeeded(tmp_path):
    result = run_cli(tmp_path, runs(), 1)
    assert result.returncode == 0, result.stderr
    assert "GREEN" in result.stdout


def test_red_when_a_job_is_missing(tmp_path):
    result = run_cli(tmp_path, runs(drop=EXPECTED[0]), 1)
    assert result.returncode == 1
    assert "missing job" in result.stderr


def test_red_when_a_job_failed(tmp_path):
    result = run_cli(tmp_path, runs({EXPECTED[0]: "failure"}), 1)
    assert result.returncode == 1


def test_red_when_a_non_pr_job_was_skipped(tmp_path):
    name = next(n for n in EXPECTED if n not in SKIPPED_ON_PUSH)
    result = run_cli(tmp_path, runs({name: "skipped"}), 1)
    assert result.returncode == 1


def test_red_when_no_push_run_exists(tmp_path):
    result = run_cli(tmp_path, runs(), 0)
    assert result.returncode == 1
    assert "no push-event run" in result.stderr


def test_red_when_nothing_ran(tmp_path):
    result = run_cli(tmp_path, [], 1)
    assert result.returncode == 1


WORKFLOWS = {
    "ci.yml": """name: ci
on:
  push:
    branches: [main]
  pull_request:
jobs:
  named:
    name: named job
    runs-on: ubuntu-24.04
    steps:
      - name: a step name is not a job name
        run: "true"
  unnamed:
    runs-on: ubuntu-24.04
  pr-only:
    name: pr only
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-24.04
  sharded:
    name: shard ${{ matrix.shard }}
    strategy:
      matrix:
        shard: [1, 2]
    runs-on: ubuntu-24.04
""",
    "manual.yml": """on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:
jobs:
  always:
    if: github.event_name != 'workflow_dispatch'
    runs-on: ubuntu-24.04
  dispatched:
    if: always() && github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-24.04
""",
    "phone.yml": """on:
  push:
    branches: [main]
    paths: ["phone/**"]
jobs:
  phone:
    name: phone build
    runs-on: ubuntu-24.04
""",
    "nightly.yml": """on:
  schedule:
    - cron: "0 0 * * *"
jobs:
  nightly:
    runs-on: ubuntu-24.04
""",
}


def fixture_jobs(tmp_path, monkeypatch):
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    for name, text in WORKFLOWS.items():
        (folder / name).write_text(text)
    monkeypatch.setattr(ci_verdict, "ROOT", tmp_path)
    return {job.name: job for job in ci_verdict.push_jobs()}


def test_reads_every_push_job_by_its_check_run_name(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    want = {"named job", "unnamed", "pr only", "shard 1", "shard 2", "always", "dispatched"}
    assert set(jobs) == want | {"phone build"}
    assert {n for n, j in jobs.items() if j.may_skip} == {"pr only", "dispatched"}
    assert {n: j.paths for n, j in jobs.items() if j.paths} == {"phone build": ("phone/**",)}


def test_path_filtered_job_is_required_when_its_paths_changed(tmp_path, monkeypatch):
    jobs = list(fixture_jobs(tmp_path, monkeypatch).values())
    green = []
    for job in jobs:
        if job.paths is None:
            conclusion = "skipped" if job.may_skip else "success"
            green.append({"name": job.name, "status": "completed", "conclusion": conclusion})
    missing = ["missing job: phone build"]
    assert ci_verdict.verdict(green, 1, jobs, ["README.md"]) == []
    assert ci_verdict.verdict(green, 1, jobs, ["phone/app/Main.kt"]) == missing
    # Unknown changed files fail closed: the filtered workflow is then required.
    assert ci_verdict.verdict(green, 1, jobs, None) == missing
    failed = green + [{"name": "phone build", "status": "completed", "conclusion": "failure"}]
    red = ["not green: phone build (failure)"]
    assert ci_verdict.verdict(failed, 1, jobs, ["README.md"]) == red
    no_unnamed = [r for r in green if r["name"] != "unnamed"]
    assert ci_verdict.verdict(no_unnamed, 1, jobs, []) == ["missing job: unnamed"]
    assert ci_verdict.verdict(green, 1, jobs, [], total=len(green) + 1) == [
        f"read only {len(green)} of {len(green) + 1} check-runs"
    ]


def test_filter_globs_follow_github_rules():
    deep, flat = ci_verdict.glob_regex("android/**"), ci_verdict.glob_regex("scripts/*.py")
    assert deep.fullmatch("android/app/src/Main.kt")
    assert flat.fullmatch("scripts/gen_tokens.py")
    assert not flat.fullmatch("scripts/sub/gen.py")
    assert not ci_verdict.glob_regex("scripts/gen_tokens.py").fullmatch("scripts/gen_tokensXpy")


def test_red_when_changed_files_are_unknown(tmp_path):
    # With the changed files unknown, the path-filtered phone jobs must have run too.
    result = run_cli(tmp_path, runs(), 1, None)
    assert result.returncode == 1
    assert "missing job: android" in result.stderr


SHA = "a" * 40
BEFORE = "b" * 40


def fake_gh(activity, diff, calls):
    def gh(args):
        path = args[1]
        calls.append(path)
        if path.startswith("repos/o/r/activity"):
            return activity
        if path == f"repos/o/r/compare/{BEFORE}...{SHA}":
            return diff
        raise AssertionError(f"unexpected gh call: {path}")

    return gh


def test_changed_reads_the_whole_push_range(monkeypatch):
    # The push changed android/ in an earlier commit and ended with a docs-only commit.
    entry = {"activity_type": "pr_merge", "before": BEFORE, "after": SHA}
    files = [
        {"filename": "android/app/Main.kt"},
        {"filename": "README.md"},
        {"filename": "docs/new.md", "previous_filename": "phone/old.md"},
    ]
    calls = []
    diff = {"status": "ahead", "files": files}
    monkeypatch.setattr(ci_verdict, "gh_json", fake_gh([entry], diff, calls))
    got = ci_verdict.changed(SHA, "o/r")
    assert got == ["android/app/Main.kt", "README.md", "phone/old.md", "docs/new.md"]
    # Only the push record and its whole range are read, never the last commit alone.
    assert calls == ["repos/o/r/activity?ref=refs/heads/main&per_page=100", calls[1]]
    assert calls[1] == f"repos/o/r/compare/{BEFORE}...{SHA}"


def test_changed_is_unknown_without_one_clean_push(monkeypatch):
    ok = {"activity_type": "push", "before": BEFORE, "after": SHA}
    ahead = {"status": "ahead", "files": [{"filename": "README.md"}]}
    cases = [
        ([], ahead),  # not in the last 100 records
        ([{**ok, "activity_type": "force_push"}], ahead),
        ([{**ok, "before": "0" * 40}], ahead),  # the branch was created by this push
        ([ok, ok], ahead),  # the same SHA was pushed twice
        ([ok], {"status": "diverged", "files": []}),
        ([ok], {"status": "ahead", "files": [{"filename": f"f{i}"} for i in range(300)]}),
    ]
    for activity, diff in cases:
        monkeypatch.setattr(ci_verdict, "gh_json", fake_gh(activity, diff, []))
        assert ci_verdict.changed(SHA, "o/r") is None, (activity, diff.get("status"))
    monkeypatch.setattr(ci_verdict, "gh_json", fake_gh([ok], ahead, []))
    assert ci_verdict.changed(SHA, "o/r") == ["README.md"]


def test_gates_read_both_comparisons(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    assert jobs["always"].only_on is None
    assert jobs["always"].never_on == {"workflow_dispatch"}
    assert jobs["dispatched"].only_on == {"workflow_dispatch"}
    assert jobs["always"].skipped_on("workflow_dispatch")
    assert not jobs["always"].skipped_on("push")
    assert jobs["pr only"].skipped_on("push")
    assert not jobs["pr only"].skipped_on("pull_request")


def test_mixed_gate_is_refused(tmp_path, monkeypatch):
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    gate = "github.event_name == 'push' && github.event_name != 'schedule'"
    text = f"on:\n  push:\n    branches: [main]\njobs:\n  odd:\n    if: {gate}\n"
    (folder / "mixed.yml").write_text(text + "    runs-on: ubuntu-24.04\n")
    monkeypatch.setattr(ci_verdict, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="cannot read the if: of odd"):
        ci_verdict.push_jobs()


def check(name, conclusion, event):
    return {"name": name, "status": "completed", "conclusion": conclusion, "event": event}


def push_green(jobs):
    return [
        check(job.name, "skipped" if job.may_skip else "success", "push")
        for job in jobs.values()
        if job.paths is None
    ]


def test_manual_run_of_the_same_sha_keeps_a_green_push_green(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    # openshell-live.yml skips its push job on a manual run of the same SHA.
    manual = [
        check("always", "skipped", "workflow_dispatch"),
        check("dispatched", "success", "workflow_dispatch"),
    ]
    assert ci_verdict.verdict(push_green(jobs) + manual, 1, list(jobs.values()), []) == []


def test_manual_run_never_stands_in_for_the_push_run(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    without = [r for r in push_green(jobs) if r["name"] != "always"]
    for conclusion in ("skipped", "success"):
        manual = [check("always", conclusion, "workflow_dispatch")]
        got = ci_verdict.verdict(without + manual, 1, list(jobs.values()), [])
        assert got == ["missing job: always"], conclusion
    skipped = [
        dict(r, conclusion="skipped") if r["name"] == "always" else r for r in push_green(jobs)
    ]
    got = ci_verdict.verdict(skipped, 1, list(jobs.values()), [])
    assert got == ["not green: always (skipped)"]


def test_check_runs_take_the_event_of_their_workflow_run():
    flows = [
        {"check_suite_id": 1, "event": "push"},
        {"check_suite_id": 2, "event": "workflow_dispatch"},
    ]
    actions = {"slug": "github-actions"}
    checks = [
        {"name": "a", "app": actions, "check_suite": {"id": 1}},
        {"name": "b", "app": actions, "check_suite": {"id": 2}},
        {"name": "Socket Security", "app": {"slug": "socket-security"}, "check_suite": {"id": 9}},
    ]
    events = [c["event"] for c in ci_verdict.with_events(checks, flows)]
    assert events == ["push", "workflow_dispatch", "external"]
    orphan = [{"name": "c", "app": actions, "check_suite": {"id": 3}}]
    with pytest.raises(SystemExit, match="no workflow run found for check-run c"):
        ci_verdict.with_events(orphan, flows)


def test_allow_no_push_judges_a_pull_request_head(tmp_path, monkeypatch):
    jobs = fixture_jobs(tmp_path, monkeypatch)
    pr_head = [
        check(job.name, "skipped" if job.skipped_on("pull_request") else "success", "pull_request")
        for job in jobs.values()
        if job.paths is None
    ]
    names = [job.name for job in jobs.values() if job.paths is None]
    assert ci_verdict.verdict(pr_head, 0, list(jobs.values()), [], allow_no_push=True) == []
    # Without the flag the same SHA is not a push to main.
    got = ci_verdict.verdict(pr_head, 0, list(jobs.values()), [])
    assert got == ["no push-event run exists for this SHA"] + [f"missing job: {n}" for n in names]
    # A manual run never stands in, even with the flag.
    manual = [dict(r, event="workflow_dispatch") for r in pr_head]
    got = ci_verdict.verdict(manual, 0, list(jobs.values()), [], allow_no_push=True)
    assert [p for p in got if p.startswith("missing job")] == [f"missing job: {n}" for n in names]


def test_pr_head_range_is_the_three_dot_diff_against_main(monkeypatch):
    calls = []

    def gh(args):
        calls.append(args[1])
        assert args[1] == f"repos/o/r/compare/main...{SHA}", args
        return reply

    monkeypatch.setattr(ci_verdict, "gh_json", gh)
    files = [{"filename": "android/app/Main.kt"}, {"filename": "README.md"}]
    for status in ("ahead", "diverged"):
        reply = {"status": status, "files": files}
        assert ci_verdict.changed(SHA, "o/r", pr_head=True) == ["android/app/Main.kt", "README.md"]
    for reply in ({"status": "identical", "files": []}, {"status": "behind", "files": files}):
        assert ci_verdict.changed(SHA, "o/r", pr_head=True) is None, reply["status"]
    reply = {"status": "ahead", "files": [{"filename": f"f{i}"} for i in range(300)]}
    assert ci_verdict.changed(SHA, "o/r", pr_head=True) is None
    # A pull request head is never looked up in main's push records.
    assert all("/activity" not in c for c in calls)


def test_pull_request_paths_match_push_paths():
    # changed(pr_head=True) judges pull_request runs by the push filter, so they must agree.
    walked = 0
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        head = wf.read_text().partition("\njobs:\n")[0] + "\n"
        blocks = {}
        for event in ("push", "pull_request"):
            found = re.search(rf"^  {event}:[ \t]*\n((?:(?:    .*)?\n)*)", head, flags=re.M)
            if found:
                blocks[event] = ci_verdict.push_paths(found.group(1), wf)
        if blocks.get("push") is not None and "pull_request" in blocks:
            walked += 1
            assert blocks["pull_request"] == blocks["push"], wf.name
    assert walked >= 2  # android.yml and ios.yml
