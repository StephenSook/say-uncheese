"""The evidence page may publish only the facts in the saved rows."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

import verify_evidence as base

CLI = [sys.executable, "-B", "-I", "scripts/gen_evidence.py"]
FIXTURE = next(Path(__file__).with_name("fixtures").glob("e2/*/summary.json"))


def generate(*args):
    return subprocess.run([*CLI, *args], capture_output=True, text=True, cwd=base.ROOT)


def test_published_evidence_is_current():
    result = generate("--check")
    assert result.returncode == 0, result.stderr


def test_stale_file(tmp_path):
    output = tmp_path / "page.ts"
    args = ("--output", output, "--e2-dir", tmp_path)
    assert generate(*args).returncode == 0
    assert generate(*args, "--check").returncode == 0
    output.write_text("hand edit")
    result = generate(*args, "--check")
    assert result.returncode == 1 and "stale" in result.stderr
    assert output.read_text() == "hand edit"


def test_newest_by_run_id(tmp_path):
    data = json.loads(FIXTURE.read_bytes())
    for name, stamp in [("a", data["run_id"]), ("z", "20261221T050000.000000Z")]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "summary.json").write_text(json.dumps(data | {"run_id": stamp}))
    output = tmp_path / "page.ts"
    result = generate("--output", output, "--e2-dir", tmp_path)
    assert result.returncode == 0, result.stderr
    assert data["run_id"] in output.read_text()
    assert "20261221T050000.000000Z" not in output.read_text()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema", "different"),
        ("build", "bad"),
        ("run_id", "unknown"),
        ("per_arm", 0),
        ("kind", "other"),
        ("arms", {}),
        ("attempts", 5),
        ("regranted", 1),
        ("refused", -1),
        ("control_ok", True),
        ("control_ok", 5),
    ],
)
def test_bad_summary_preserves_page(tmp_path, field, value):
    data = json.loads(FIXTURE.read_bytes())
    path = data["paths"][0]
    arm = path["arms"]["guard"]
    target = next(obj for obj in (data, path, arm) if field in obj)
    target[field] = value
    if field == "attempts":
        arm["refused"] = value
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps(data))
    output = tmp_path / "page.ts"
    output.write_text("keep")
    result = generate("--e2-dir", tmp_path, "--output", output)
    assert result.returncode == 1 and field in result.stderr
    assert output.read_text() == "keep"


@pytest.mark.parametrize(
    ("event", "words"),
    [
        ("download.cut", "closed"),
        ("fetch.denied", "denied"),
        ("regrant.refused", "Our gateway guard"),
        ("card.replacement_verified", "rebuilt card"),
    ],
)
def test_missing_helper_row_removes_only_its_clause(event, words):
    from scripts.gen_evidence import helper_facts

    gate = base.ROOT / "evidence/core-scene/GATE.json"
    _, rows, files = base.read_folder(gate.parent / json.loads(gate.read_bytes())["run"])
    receipt = json.loads(files["receipt.json"])
    commit = next(row for row in rows if row["event"] == "takeback.committed")
    helper = next(iter(commit["bindings"]))
    before = helper_facts(rows, commit, helper, receipt)
    assert words in before["sentence"]
    kept = [r for r in rows if not (r.get("helper") == helper and r["event"] == event)]
    after = helper_facts(kept, commit, helper, receipt)
    assert words not in after["sentence"]
    assert ("Our gateway guard" if event == "download.cut" else "closed") in after["sentence"]


@pytest.mark.parametrize("field", ["request_id", "method", "matched_rule_id"])
def test_unmatched_decision_is_not_a_refusal(field):
    from scripts.gen_evidence import helper_facts

    gate = base.ROOT / "evidence/core-scene/GATE.json"
    _, rows, files = base.read_folder(gate.parent / json.loads(gate.read_bytes())["run"])
    commit = next(row for row in rows if row["event"] == "takeback.committed")
    row = next(row for row in rows if row["event"] == "regrant.refused")
    row["evidence"]["guard"][field] = "unrelated"
    facts = helper_facts(rows, commit, row["helper"], json.loads(files["receipt.json"]))
    assert "Our gateway guard" not in facts["sentence"]
    assert facts["request"] is None


def test_retry_names_its_own_enforcer():
    from scripts.gen_evidence import helper_facts

    gate = base.ROOT / "evidence/core-scene/GATE.json"
    _, rows, files = base.read_folder(gate.parent / json.loads(gate.read_bytes())["run"])
    commit = next(row for row in rows if row["event"] == "takeback.committed")
    row = next(row for row in rows if row["event"] == "fetch.denied")
    deny = row["evidence"]["deny"]
    deny["refused_by"] = deny["layer"] = "openshell_landlock"
    facts = helper_facts(rows, commit, row["helper"], json.loads(files["receipt.json"]))
    assert "OpenShell (network policy) closed" in facts["sentence"]
    assert "OpenShell (Landlock) denied" in facts["sentence"]
    assert facts["after"]["enforcer"] == "OpenShell (Landlock)"
