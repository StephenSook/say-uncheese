"""Check the isolated verifier against real record shapes and planted failures."""

import subprocess
import sys

import pytest

import verify_evidence as base
from eval import core_scene
from services.evidence import facts
from tests.eval.core_scene_folders import CASES, plant

CLI = [sys.executable, "-B", "-I", str(base.ROOT / "eval/core_scene.py")]


@pytest.mark.parametrize(("case", "failure"), CASES.items())
def test_scene(tmp_path, case, failure):
    folder = tmp_path / "run"
    plant(folder, case)
    problem = base.verify_folder(folder)
    assert (problem is not None) == (failure == "folder"), problem
    result = subprocess.run(
        [*CLI, "--verify", folder], capture_output=True, text=True, cwd=tmp_path
    )
    assert not result.stderr
    assert result.returncode == int(failure is not None), result.stdout
    if failure:
        assert f"FAIL {failure} " in result.stdout
    else:
        assert set(result.stdout.splitlines()) == {f"ok {name}" for name in CASES.values() if name}


def test_examples_match_product_facts(tmp_path):
    folder = tmp_path / "run"
    plant(folder)
    _, rows, data = base.read_folder(folder)
    push = base.loads(data["controls.json"])[-1]["evidence"]["push"]
    events = {r["event"]: r["evidence"] for r in rows if "evidence" in r}
    cut, fetch, grant = (events[k] for k in ("download.cut", "fetch.denied", "regrant.refused"))
    job = next(r for r in rows if r.get("job_id") == push["job_id"])
    records = [job, cut["load"], cut["deny"], fetch["deny"]]
    picture = dict(
        helper_id=push["helper_id"],
        host=cut["host"],
        loaded_hash=push["loaded_hash"],
        prior_load_ms=push["times"]["prior_load_ms"],
        before=cut["before"],
        after=cut["after"],
    )
    assert facts.cut(records, size=cut["size"], **picture) == facts.Fact("cut", cut)
    assert facts.fetch(records, path=fetch["path"], **picture) == facts.Fact("denied", fetch)
    records.extend([*grant["bindings"], grant["guard"], grant["gateway"]])
    assert facts.regrant(
        records, sandbox=push["sandbox"], host=cut["host"], since_ms=grant["since_ms"]
    ) == facts.Fact("refused", grant)
    card = events["card.rebuilt"]
    assert facts.rebuild({int(k): v for k, v in card["states"].items()}).status == "rebuilt"


def test_started_returns_the_helper_call_and_its_picture_request(tmp_path):
    """The judge page shows exactly the two rows this check matched, in this order."""
    folder = tmp_path / "run"
    plant(folder)
    scene = core_scene.Scene(folder)
    scene.facts()
    call, asked = scene.started()
    assert call is core_scene.one(scene.rows, "call", layer="agent", event="call")
    assert call["helper_id"] == scene.helper
    assert asked["layer"] == "openshell_http"
    assert asked["method"] == "GET"
    assert asked["path"] == scene.job["picture_path"]
    assert asked["tool_call_id"] == call["tool_call_id"]
    assert asked["call_source"] == call["source"]


def test_missing_directory(tmp_path):
    result = subprocess.run(
        [*CLI, "--verify", tmp_path / "missing"], capture_output=True, text=True
    )
    assert result.returncode == 1 and result.stdout.startswith("FAIL folder ")
    assert not result.stderr


def test_selftest():
    result = subprocess.run([*CLI, "--selftest"], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{len(CASES)} of {len(CASES)} passed" in result.stdout


@pytest.mark.parametrize("late,ok", [(-1, False), (0, True), (20, True), (21, False)])
def test_the_log_copy_of_an_event_may_come_a_little_late(late, ok):
    """The checker keeps its own limit. It must accept what the product accepts, no more."""
    from services.evidence.collector import LATE_MS

    assert core_scene.LATE_MS == LATE_MS == 20
    row = {"time_ms": 1_797_775_172_586, "sandbox_time_ms": 1_797_775_172_586 + late}
    if ok:
        assert core_scene.bounds(row) == tuple(sorted(row.values()))
    else:
        with pytest.raises(core_scene.Problem, match="inconsistent sandbox clocks"):
            core_scene.bounds(row)
