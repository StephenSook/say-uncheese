"""Only a verified run with all the displayed facts may replace the saved page."""

import json
import subprocess
import sys

import pytest

import verify_evidence as base
from eval import core_scene
from scripts import gen_judge
from services.evidence.run_folder import write_run
from tests.eval.core_scene_folders import plant

CLI = [sys.executable, "-B", "-I", "scripts/gen_judge.py"]


def generate(tmp_path, *args):
    return subprocess.run(
        [*CLI, "--gate", tmp_path / "gate.json", "--output", tmp_path / "run.ts", *args],
        capture_output=True,
        text=True,
        cwd=base.ROOT,
    )


def gate(tmp_path, status="PASS"):
    (tmp_path / "gate.json").write_text(json.dumps(dict(status=status, run="sample")))
    return tmp_path / "sample"


def test_published_run_is_current():
    result = subprocess.run([*CLI, "--check"], capture_output=True, text=True, cwd=base.ROOT)
    assert result.returncode == 0, result.stderr


def test_loads_from_cut(tmp_path):
    _, _, events, _ = sample(tmp_path)
    load = events["download.cut"]["evidence"]["load"]
    loads = gen_judge.saved_run(tmp_path / "gate.json")["loads"]
    assert [item["hash"] for item in loads if item["inCut"]] == [load["policy_hash"][:12]]


def load(hash_char, time_ms, **extra):
    row = dict(
        layer="openshell_policy",
        event="LOADED",
        policy_hash=hash_char * 64,
        message="reloaded",
        time_ms=time_ms,
    )
    return row | extra


def test_only_loads_with_their_own_numbers():
    initial = load("a", 1, message="[version:7]")
    numbered = load("a", 2, generation=11)
    reload = load("a", 30)
    assert gen_judge.policy_loads([initial, numbered, reload], reload, 20) == [
        dict(hash="a" * 12, version=7, inCut=False, when="start", sameAsStart=False),
        dict(hash="a" * 12, generation=11, inCut=False, when="before", sameAsStart=True),
        dict(hash="a" * 12, inCut=True, when="after", sameAsStart=True),
    ]
    with pytest.raises(ValueError, match="policy load"):
        gen_judge.policy_loads([initial | dict(event="ignored")], reload, 20)


def test_loads_are_placed_by_time_around_the_take_back():
    # The saved run: the start policy, the photo grant, then the take-back restores
    # the start policy's exact hash.
    start, grant, restored = load("a", 100), load("b", 200), load("a", 400)
    loads = gen_judge.policy_loads([restored, grant, start], restored, 300)
    assert [(x["hash"][0], x["when"], x["sameAsStart"]) for x in loads] == [
        ("a", "start", False),
        ("b", "before", False),
        ("a", "after", True),
    ]


def test_missing_gate_and_stale_copy(tmp_path):
    output = tmp_path / "run.ts"
    output.write_text("committed page")
    # A missing gate fails both modes and leaves the committed page as it was.
    for mode in ((), ("--check",)):
        result = generate(tmp_path, *mode)
        assert result.returncode == 1 and "missing gate file" in result.stderr
        assert output.read_text() == "committed page"
    sample(tmp_path)
    assert generate(tmp_path, "--check").returncode == 0
    output.write_text("hand edit")
    assert generate(tmp_path, "--check").returncode == 1
    assert output.read_text() == "hand edit"


def test_missing_layer_label_keeps_previous_page(tmp_path, monkeypatch, capsys):
    _, _, events, _ = sample(tmp_path)
    layer = events["download.cut"]["evidence"]["deny"]["layer"]
    words = tmp_path / "words.ts"
    words.write_text(gen_judge.WORDS.read_text().replace(layer, "other_layer"))
    monkeypatch.setattr(gen_judge, "WORDS", words)
    output = tmp_path / "run.ts"
    output.write_text("keep")
    monkeypatch.setattr(
        sys,
        "argv",
        ["gen_judge.py", "--gate", str(tmp_path / "gate.json"), "--output", str(output)],
    )
    assert gen_judge.main() == 1
    assert layer in capsys.readouterr().err
    assert output.read_text() == "keep"


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        ("wrong-generation", "PASS", "cut"),
        ("valid", "FAIL", "status"),
    ],
)
def test_invalid_input_keeps_old_page(tmp_path, case, status, error):
    folder = gate(tmp_path, status)
    plant(folder, case)
    output = tmp_path / "run.ts"
    output.write_text("keep")
    result = generate(tmp_path)
    assert result.returncode == 1
    assert error in result.stderr
    assert output.read_text() == "keep"


def sample(tmp_path, build=None):
    seed = tmp_path / "seed"
    plant(seed)
    run, rows, data = base.read_folder(seed)
    controls = base.loads(data["controls.json"])
    if build:
        run["build"] = controls[-1]["build"] = build
    events = {r["event"]: r for r in rows}
    folder = gate(tmp_path)
    receipt = base.loads(data["receipt.json"])
    write_run(
        folder,
        records=rows,
        controls=controls,
        receipt=receipt,
        attempts=[
            base.loads(line) | {"run_id": folder.name if i else "prior"}
            for i, line in enumerate(data["attempts.jsonl"].splitlines())
        ],
        **{
            k: run[k]
            for k in ("build", "scenario", "started_at", "finished_at", "complete", "inputs")
        },
    )
    assert not any(core_scene.verify(folder).values())
    result = generate(tmp_path)
    assert result.returncode == 0, result.stderr
    return folder, run, events, receipt


def cut_pair(folder):
    return next(
        row
        for row in base.loads((folder / "controls.json").read_bytes())
        if row["name"] == "cut-pair"
    )


def test_saved_facts(tmp_path):
    folder, run, events, receipt = sample(tmp_path)
    fetch = events["fetch.denied"]["evidence"]
    assert generate(tmp_path, "--check").returncode == 0
    source = (tmp_path / "run.ts").read_text()
    saved = json.loads(source.split("export const run = ")[1].removesuffix(";\n"))
    cut = events["download.cut"]["evidence"]
    deny = cut["deny"]
    commit = events["takeback.committed"]["time_ms"]
    assert saved["id"] == folder.name
    assert saved["build"] == run["build"]
    assert saved["day"] == run["started_at"][:10]
    call = events["call"]
    _, rows, _ = base.read_folder(folder)
    request = next(
        row
        for row in rows
        if row["layer"] == "openshell_http"
        and row["tool_call_id"] == call["tool_call_id"]
        and row["call_source"] == call["source"]
    )
    assert saved["helper"] == dict(
        tool=call["tool"], command=call["command"], method=request["method"], path=request["path"]
    )
    arrived = cut_pair(folder)["helper_bytes"]
    assert 0 < arrived["push"] <= cut["after"]["bytes_sent"] < cut["size"] == arrived["withhold"]
    assert saved["push"] == dict(
        sent=cut["after"]["bytes_sent"], arrived=arrived["push"], size=cut["size"], finished=False
    )
    assert saved["withhold"] == dict(
        sent=cut["size"], arrived=arrived["withhold"], size=cut["size"], finished=True
    )
    assert saved["takebackMs"] == commit
    assert saved["closedMs"] == deny["time_ms"]
    assert saved["elapsedMs"] == deny["time_ms"] - commit
    assert saved["message"] == deny["message"]
    assert saved["captured"] == deny["captured_generation"]
    assert saved["current"] == deny["current_generation"]
    assert saved["cutLayer"] == deny["layer"]
    assert saved["retryLayer"] == fetch["deny"]["layer"]
    assert saved["event"] == fetch["deny"]["event"]
    assert saved["denial"] == fetch["deny"]["message"]
    counts = "N K F failed pending unverified S U U_changed U_unknown D".split()
    assert saved["receipt"] == {k: receipt[k] for k in counts}
