"""Compare write decisions with the GET that would follow a successful write."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from services.guard import matching

ROOT = Path(__file__).resolve().parents[2]
CRATE = ROOT / "crates/guard-oracle"
HERE = Path(__file__).parent


def oracle_binary():
    if path := os.environ.get("GUARD_ORACLE_BIN"):
        return Path(path).resolve()
    # The general Python job has a fresh runner without the dedicated job's cache.
    if os.environ.get("GITHUB_RUN_ID") and os.environ.get("CI"):
        subprocess.run(["cargo", "fetch", "--locked"], cwd=CRATE, check=True)
    subprocess.run(["cargo", "build", "--offline", "--release", "--locked"], cwd=CRATE, check=True)
    return CRATE / "target/release/guard-oracle"


@pytest.fixture(scope="session")
def results():
    vectors = json.loads((HERE / "vectors.json").read_text())
    from scripts.guard_vectors import guard_verdicts

    ids = [v["id"] for v in vectors]
    assert len(set(ids)) == len(ids) >= 110
    assert all(v["why"].strip() for v in vectors)
    assert {v["write"]["method"] for v in vectors} == matching.REQUESTS.keys()
    guard = guard_verdicts(vectors)
    fields = {"id", "current_policy", "write", "withdrawn", "reads"}
    inputs = [{k: v[k] for k in fields if k in v} for v in vectors]
    run = subprocess.run(
        [oracle_binary()],
        input="".join(json.dumps(v) + "\n" for v in inputs),
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    )
    answers = [json.loads(line) for line in run.stdout.splitlines()]
    assert [a["id"] for a in answers] == ids
    return {
        v["id"]: (v, verdict, answer)
        for v, verdict, answer in zip(vectors, guard, answers, strict=True)
    }
