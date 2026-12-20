"""Run the event wrapper against real commits in disposable repositories."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import verify_evidence
from tests.eval.core_scene_folders import plant

WRAPPER = "scripts/core_gate.sh"
CHECKER = "scripts/check_core_gate.py"
GATE = "evidence/core-scene/GATE.json"
FACT = "evidence/core-scene/run/fact"
VERIFY = "eval/core_scene.py"
PASS = '{"status":"PASS","run":"run"}'
PROOF = {
    FACT: "ok",
    VERIFY: (
        "import sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--verify'\n"
        "assert (Path(sys.argv[2]) / 'fact').read_text() == 'ok'\n"
    ),
}


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=fixture", "-c", "user.email=", *args], cwd=repo, text=True
    ).strip()


def write(repo, files):
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def revision(repo, files, *parents):
    write(repo, files)
    git(repo, "update-index", "--add", "--", *files)
    args = [arg for parent in parents for arg in ("-p", parent)]
    sha = git(repo, "commit-tree", git(repo, "write-tree"), "-m", "fixture", *args)
    git(repo, "update-ref", "HEAD", sha)
    return sha


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "work")
    scripts = {name: Path(name).read_text() for name in (WRAPPER, CHECKER)}
    base = revision(tmp_path, {**scripts, **PROOF})
    git(tmp_path, "update-ref", "refs/remotes/origin/main", base)
    return tmp_path


def run(repo, event="pull_request", base="main", before="", wrapper=WRAPPER):
    env = dict(os.environ, EVENT=event, BASE_REF=base, BEFORE=before)
    env["PATH"] = f"{Path(sys.executable).parent}:{env['PATH']}"
    result = subprocess.run(["bash", wrapper], cwd=repo, env=env, capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def test_pr_cannot_empty_gated(repo):
    edited, count = re.subn(r"(?m)^GATED = .*$", "GATED = ()", Path(CHECKER).read_text())
    assert count == 1
    revision(repo, {CHECKER: edited, "ios/x": ""}, "HEAD")
    code, output = run(repo)
    assert code == 1, output
    assert CHECKER in output and "ios/x" in output


def test_gate_only_then_mixed_pr(repo):
    revision(repo, {GATE: PASS}, "HEAD")
    code, output = run(repo)
    assert code == 0, output
    revision(repo, {"ios/x": ""}, "HEAD")
    code, output = run(repo)
    assert code == 1, output
    assert GATE in output and "ios/x" in output


def test_separation_even_after_pass(repo):
    base = revision(repo, {GATE: PASS}, "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    changes = {
        WRAPPER: Path(WRAPPER).read_text() + "\n",
        VERIFY: PROOF[VERIFY] + "\n",
        FACT + ".extra": "changed",
        ".github/workflows/ci.yml": "",
        "ios/x": "",
    }
    revision(repo, changes, "HEAD")
    code, output = run(repo)
    assert code == 1, output
    assert all(path in output for path in changes), output


def test_platform_workflow_ships_with_its_code(repo):
    # Only ci.yml runs the gate. A platform's own workflow belongs with that platform's code.
    base = revision(repo, {GATE: PASS}, "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    revision(repo, {".github/workflows/ios.yml": "", "ios/x": ""}, "HEAD")
    code, output = run(repo)
    assert code == 0, output
    assert "1 gated" in output


@pytest.mark.parametrize("path", [CHECKER, GATE, FACT, VERIFY])
def test_reads_only_base_files(repo, path):
    base = revision(repo, {GATE: PASS}, "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    revision(repo, {"ios/x": ""}, "HEAD")
    # Change the checkout without changing the diff. Separation cannot mask a bad read.
    write(repo, {path: "invalid"})
    code, output = run(repo)
    assert code == 0, output
    assert "1 gated" in output


def test_the_real_verifier_runs_on_a_real_run_folder(repo):
    # The checker copies files from the base commit. A verifier that misses one of its own
    # modules, or a code file that the run names, would keep the gate closed for ever.
    folder = repo / "evidence/core-scene/real"
    plant(folder, "valid")
    proof = {str(p.relative_to(repo)): p.read_text() for p in folder.iterdir()}
    code = [VERIFY, "verify_evidence.py", *verify_evidence.INPUTS]
    proof |= {name: Path(name).read_text() for name in code}
    base = revision(repo, {GATE: PASS.replace('"run":"run"', '"run":"real"'), **proof}, "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    revision(repo, {"ios/x": ""}, "HEAD")
    code, output = run(repo)
    assert code == 0, output
    assert "1 gated" in output
    # Evidence from older code must close the gate again.
    stale = revision(repo, {"services/ledger/ledger.py": "changed"}, base)
    git(repo, "update-ref", "refs/remotes/origin/main", stale)
    revision(repo, {"ios/y": ""}, "HEAD")
    code, output = run(repo)
    assert code == 1 and "CLOSED" in output, output


def test_closed_base_and_event_routing(repo):
    revision(repo, {"ios/line\nbreak": ""}, "HEAD")
    assert run(repo, base="design") == (0, "base is design, not main: gate not applied\n")
    code, output = run(repo, event="unknown")
    assert code == 1 and "unknown event" in output
    write(repo, {GATE: PASS})
    code, output = run(repo)
    assert code == 1 and "CLOSED" in output, output


def test_trusted_wrapper_outside_checkout(repo, tmp_path_factory):
    trusted = tmp_path_factory.mktemp("trusted") / "gate.sh"
    trusted.write_text(Path(WRAPPER).read_text())
    revision(repo, {WRAPPER: "exit 0\n", "ios/x": ""}, "HEAD")
    code, output = run(repo, wrapper=trusted)
    assert code == 1 and WRAPPER in output and "ios/x" in output, output


@pytest.mark.parametrize("before", ["", "0" * 40, "HEAD"])
def test_push_requires_before_for_linear_history(repo, before):
    revision(repo, {"file": ""}, "HEAD")
    code, output = run(repo, event="push", before=before)
    assert code == 1 and "BEFORE" in output, output


def test_push_checks_whole_range(repo):
    before = git(repo, "rev-parse", "HEAD")
    revision(repo, {"ios/x": ""}, "HEAD")
    revision(repo, {"file": ""}, "HEAD")
    code, output = run(repo, event="push", before=before)
    assert code == 1 and "ios/x" in output, output


def test_push_merge_fallback_and_explicit_before(repo):
    base = git(repo, "rev-parse", "HEAD")
    first = revision(repo, {"ios/x": ""}, base)
    git(repo, "read-tree", base)
    second = revision(repo, {"file": ""}, base)
    revision(repo, {"ios/x": ""}, first, second)
    code, output = run(repo, event="push")
    assert code == 0 and "0 gated" in output, output
    code, output = run(repo, event="push", before="0" * 40)
    assert code == 1 and "BEFORE" in output, output
    code, output = run(repo, event="push", before=base)
    assert code == 1 and "ios/x" in output, output


def test_root_push_rejects_even_a_supplied_before(repo):
    code, output = run(repo, event="push", before=git(repo, "rev-parse", "HEAD"))
    assert code == 1 and "root" in output, output


def test_rewritten_push_compares_tips(repo):
    base = git(repo, "rev-parse", "HEAD")
    before = revision(repo, {"ios/x": ""}, base)
    git(repo, "read-tree", base)
    revision(repo, {"file": ""}, base)
    code, output = run(repo, event="push", before=before)
    assert code == 1 and "ios/x" in output, output
