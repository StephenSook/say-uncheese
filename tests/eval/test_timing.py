"""Check the E4 timing file: commit to each helper's CONFIG:LOADED line."""

import json
import shutil

import pytest

from eval import timing

COMMIT = {"layer": "broker", "event": "takeback.committed", "time_ms": 1000, "revision": 2}


def load(time_ms):
    return {"layer": "openshell_policy", "event": "LOADED", "origin": "sandbox", "time_ms": time_ms}


def test_times_are_measured_from_the_commit_and_sorted():
    records = [COMMIT, load(1450), load(1200), load(1300)]
    assert timing.run_times(records) == [200, 300, 450]


def test_a_run_without_loads_has_no_times():
    assert timing.run_times([COMMIT]) is None


@pytest.mark.parametrize(
    "records",
    [
        # A load before the commit is not this withdrawal's load.
        [COMMIT, load(999)],
        [COMMIT, COMMIT | {"time_ms": 1001}, load(1200)],
        [load(1200)],
        [COMMIT | {"time_ms": None}, load(1200)],
        [COMMIT, load(1200.5)],
        [COMMIT, load(1100), load(1200), load(1300), load(1400)],
    ],
)
def test_refuses_runs_it_cannot_time(records):
    with pytest.raises((ValueError, TypeError)):
        timing.run_times(records)


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """Folders as eval/run_takeback.py leaves them, with records held in memory."""
    root = tmp_path / "takeback"
    root.mkdir()
    held = {}

    def add(name, case, outcome, records):
        folder = root / name
        folder.mkdir()
        (folder / "attempts.jsonl").write_text(json.dumps({"case": case, "outcome": outcome}))
        if records is not None:
            (folder / "records.json").write_text("[]")
            held[name] = records

    monkeypatch.setattr(
        timing.takeback, "totals", lambda root: {"build": "b" * 40, "attempts": len(held) + 1}
    )
    monkeypatch.setattr(
        timing.takeback, "checked_folder", lambda folder, build: (None, held[folder.name], None)
    )
    add(
        "20261222T000001.000000Z",
        "downloading",
        "pass",
        [COMMIT, load(1400), load(1100), load(1200)],
    )
    add("20261222T000002.000000Z", "one-out", "pass", [COMMIT, load(3000), load(2000), load(2500)])
    # Failed before any policy push: no loads, so no times.
    add("20261222T000003.000000Z", "all-made", "fail", [COMMIT])
    # Two of three helpers loaded: listed, but not counted as every helper loaded.
    add("20261222T000004.000000Z", "downloading", "fail", [COMMIT, load(1500), load(1600)])
    # An attempt without counts.
    add("20261222T000005.000000Z", "one-out", "timeout", None)
    return root


def test_write_then_check(runs, tmp_path, capsys):
    out = tmp_path / "e4" / "timing.json"
    assert timing.main(["--write", "--root", str(runs), "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert [r["commit_to_loaded_ms"] for r in data["runs"]] == [
        [100, 200, 400],
        [1000, 1500, 2000],
        [500, 600],
    ]
    assert [r["helpers_loaded"] for r in data["runs"]] == [3, 3, 2]
    assert data["every_helper_loaded"] == {
        "runs": 2,
        "min_ms": 400,
        "median_ms": 1200,
        "max_ms": 2000,
    }
    capsys.readouterr()
    assert timing.main(["--check", "--root", str(runs), "--out", str(out)]) == 0


def test_check_fails_on_a_changed_file(runs, tmp_path, capsys):
    out = tmp_path / "timing.json"
    assert timing.main(["--write", "--root", str(runs), "--out", str(out)]) == 0
    out.write_text(out.read_text().replace('"max_ms": 2000', '"max_ms": 1999'))
    assert timing.main(["--check", "--root", str(runs), "--out", str(out)]) == 1
    assert "does not match" in capsys.readouterr().err


def test_check_fails_without_runs_or_file(tmp_path, capsys):
    assert timing.main(["--check", "--root", str(tmp_path), "--out", str(tmp_path / "x")]) == 1
    assert "Invalid or missing take-back evidence" in capsys.readouterr().err


def test_chain_checked_visits_with_a_load_before_the_commit_are_refused(tmp_path, capsys):
    # The in-memory visits carry an old saved load time. The whole pipeline, chain checks
    # included, must refuse to time them rather than report a negative time.
    from tests.eval.test_run_takeback import visit

    out = tmp_path / "evidence"
    out.mkdir()
    _, folder = visit(tmp_path, 1)
    shutil.copytree(folder, out / folder.name)
    assert timing.main(["--write", "--root", str(out), "--out", str(tmp_path / "t.json")]) == 1
    assert not (tmp_path / "t.json").exists()
    assert "Invalid or missing take-back evidence (ValueError)" in capsys.readouterr().err


def test_saved_timing_matches_the_saved_runs(capsys):
    # The file and the runs arrive together. Either both are absent, or the file matches.
    runs = timing.takeback.DEFAULT
    saved = runs.is_dir() and any(p.name != "summary.json" for p in runs.iterdir())
    assert saved == timing.OUT.exists()
    if saved:
        assert timing.main(["--check"]) == 0, capsys.readouterr().err
