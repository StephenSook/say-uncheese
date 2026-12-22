"""Check that all three apps draw the cards from one source."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from services.renderer_py.render import CARDS

ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = [
    "web/src/c/cards.gen.ts",
    "ios/SayUncheese/Design/CardArt.swift",
    "android/app/src/main/java/app/sayuncheese/android/design/CardArt.kt",
]


def check(root, *args):
    command = [sys.executable, "-B", "-I", "scripts/gen_cards.py", *args]
    return subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)


@pytest.fixture
def copy(tmp_path):
    for name in ["scripts/gen_cards.py", "design/cards.json", "design/tokens.json", *OUTPUTS]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    return tmp_path


def test_each_picture_card_has_one_drawing_in_every_app():
    assert check(ROOT, "--check").returncode == 0
    drawn = json.loads((ROOT / "design/cards.json").read_text())["cards"]
    assert {name + "-v1" for name in drawn} == set(CARDS)


def test_helpers_have_shared_drawings():
    data = json.loads((ROOT / "design/cards.json").read_text())
    assert data["helpers"] == {"helper-1": "helper", "helper-2": "penguin", "helper-3": "reindeer"}
    for name in data["helpers"].values():
        assert 10 <= len(data["art"][name]) <= 16
    result = check(ROOT, "--check")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("helpers", [{"bad": "helper"}, {"helper-1": "missing"}, {}])
def test_refuse_bad_helper_mapping(copy, helpers):
    source = copy / "design/cards.json"
    data = json.loads(source.read_text())
    data["helpers"] = helpers
    source.write_text(json.dumps(data))
    result = check(copy)
    assert result.returncode == 1 and "helper" in result.stderr


def test_changing_only_the_helper_mapping_changes_all_three_apps(copy):
    source = copy / "design/cards.json"
    data = json.loads(source.read_text())
    data["helpers"] = {"helper-1": "wordmark"}
    source.write_text(json.dumps(data))
    result = check(copy, "--check")
    assert result.returncode == 1
    for output in OUTPUTS:
        assert f"stale: {output}" in result.stderr


@pytest.mark.parametrize("output", OUTPUTS)
def test_a_changed_output_is_stale(copy, output):
    assert check(copy, "--check").returncode == 0
    with (copy / output).open("a") as file:
        file.write("\n")
    result = check(copy, "--check")
    assert result.returncode == 1 and f"stale: {output}" in result.stderr


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"path": "M1 1A2 2 0 0 1 3 3"}, "unsupported path command A"),
        ({"path": "M1 1l2 2"}, "unsupported path command l"),
        ({"path": "L1 1"}, "must start with M"),
        ({"path": "M1 1L2"}, "missing number after L"),
        ({"path": "M1 1L101 2"}, "outside the drawing"),
        ({"path": "M1 1V141"}, "outside the drawing"),
        ({"path": "M1 1L.5 2"}, "unreadable path"),
        ({"fill": "navy"}, "colors from the palette"),
        ({"opacity": 0.5}, "unknown field"),
    ],
)
def test_refuse_a_layer_that_one_app_cannot_draw(copy, change, message):
    source = copy / "design/cards.json"
    data = json.loads(source.read_text())
    data["cards"]["foil"][0].update(change)
    source.write_text(json.dumps(data))
    before = [(copy / name).read_bytes() for name in OUTPUTS]
    result = check(copy)
    assert result.returncode == 1 and message in result.stderr
    assert [(copy / name).read_bytes() for name in OUTPUTS] == before
