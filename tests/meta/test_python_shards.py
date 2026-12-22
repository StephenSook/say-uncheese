"""Check file assignment, the actual pytest hook and the CI verdict."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_verdict

ROOT = Path(__file__).resolve().parents[2]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
VARIABLE = "SAY_UNCHEESE_TEST_SHARD"


@pytest.mark.parametrize("count", [1, 4, 6])
def test_partition(count):
    from scripts.pytest_shards import assign

    weights = {f"tests/test_{i}.py": i // 2 + 1 for i in range(16)}
    new = "deploy/tests/test_new.py"
    paths = [*weights, new]
    owners = assign(paths, weights, count)
    assert assign(reversed(paths), {**weights, "removed.py": 999}, count) == owners
    groups = [{p for p, owner in owners.items() if owner == i} for i in range(1, count + 1)]
    assert all(groups)
    assert set.union(*groups) == set(paths)
    assert sum(map(len, groups)) == len(paths)
    assert owners[new] == int(hashlib.sha256(new.encode()).hexdigest(), 16) % count + 1


def test_guard_collection_sees_all_its_cases():
    from scripts.pytest_shards import assign

    paths = [f"tests/guard/test_{name}.py" for name in ("collection", "guard", "v3", "ledger")]
    for weights in (dict.fromkeys(paths, 1), {}, {paths[0]: 1}):
        owners = assign(paths, weights, 4)
        assert set(owners) == set(paths)
        assert len(set(owners.values())) == 1


def test_balances_by_measured_seconds():
    from scripts.pytest_shards import assign

    weights = {"a": 5, "b": 4, "c": 3, "d": 2}
    assert assign(weights, weights, 2) == {"a": 1, "b": 2, "c": 2, "d": 1}
    measured = json.loads((ROOT / "scripts/pytest_seconds.json").read_text())
    assert measured and all(p.endswith(".py") and t >= 0 for p, t in measured.items())


@pytest.mark.parametrize("value", ["", "1", "0/6", "2/1", "1/0", "a/b", "1/4/6", " 1/2"])
def test_invalid_shard(value):
    from scripts.pytest_shards import parse_shard

    with pytest.raises(ValueError):
        parse_shard(value)


def test_selection_after_live_filter(tmp_path):
    # Run the real hook against a small tree with no timing entries.
    (tmp_path / "conftest.py").write_text((ROOT / "conftest.py").read_text())
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n@pytest.mark.live\ndef test_live(): assert False\n"
        "@pytest.mark.parametrize('n', [1, 2])\ndef test_ok(n): assert n\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    env.pop(VARIABLE, None)

    def run():
        return subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-m", "not live"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )

    report = tmp_path / "test-results/python-shard-1.txt"
    full = run()
    assert full.returncode == 0 and "2 passed" in full.stdout and not report.exists()
    env[VARIABLE] = "bad"
    invalid = run()
    assert invalid.returncode == 4 and VARIABLE in invalid.stderr
    env[VARIABLE] = "1/1"
    selected = run()
    assert selected.returncode == 0, selected.stderr
    assert report.read_text() == "selected=2 total=2 shard=1/1\n"


def test_matrix_and_verdict():
    matrix = JOBS["python"]
    strategy = matrix["strategy"]
    shards = strategy["matrix"]["shard"]
    assert strategy["fail-fast"] is False
    assert len(shards) > 1 and shards == list(range(1, len(shards) + 1))
    names = ci_verdict.expected_job_names()
    assert "${{ matrix.shard }}" in matrix["name"]
    for i in shards:
        assert matrix["name"].replace("${{ matrix.shard }}", str(i)) in names
    steps = matrix["steps"]
    tests = next(s for s in steps if s.get("run") == 'python -m pytest -q -m "not live"')
    assert tests["env"][VARIABLE] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(upload) > steps.index(tests)
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["path"] == "test-results/python-shard-${{ matrix.shard }}.txt"
    verdict = JOBS["python-verdict"]
    assert verdict["name"] == "python (ruff, tests without live)"
    assert verdict["needs"] == "python" and verdict["if"] == "always()"
    download = next(
        s for s in verdict["steps"] if s.get("uses", "").startswith("actions/download-artifact@")
    )
    assert download["with"]["pattern"] == upload["with"]["name"].replace("${{ matrix.shard }}", "*")
    assert download["with"]["merge-multiple"] is True
    assert download["with"]["path"] == "test-results"


@pytest.mark.parametrize(
    "case", ["success", "failure", "skipped", "cancelled", "zero", "unequal", "short", "missing"]
)
def test_verdict_script(tmp_path, case):
    count = len(JOBS["python"]["strategy"]["matrix"]["shard"])
    command = JOBS["python-verdict"]["steps"][-1]["run"]
    result = case if case in {"failure", "skipped", "cancelled"} else "success"
    assert "${{ needs.python.result }}" in command
    args = shlex.split(command.replace("${{ needs.python.result }}", result))
    assert args[:3] == ["python3", "-I", "scripts/check_python_shards.py"]
    assert args[3:] == [result, str(count)]
    folder = tmp_path / "test-results"
    folder.mkdir()
    for i in range(1, count + 1):
        if i == 1 and case == "missing":
            continue
        selected, total = 2, 2 * count
        if case == "zero":
            selected = {1: 0, 2: 4}.get(i, 2)
        if case == "unequal" and i == 2:
            total += 1
        if case == "short" and i == 1:
            selected -= 1
        (folder / f"python-shard-{i}.txt").write_text(
            f"selected={selected} total={total} shard={i}/{count}\n"
        )
    run = subprocess.run(
        [sys.executable, "-I", ROOT / args[2], *args[3:]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == (0 if case == "success" else 1), run.stdout + run.stderr
