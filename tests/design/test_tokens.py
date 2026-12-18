"""Check the design source and its platform outputs."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "design/tokens.json"


def test_design_source():
    data = json.loads(SOURCE.read_text())
    palette = data["palette"]
    assert {name: color["hex"] for name, color in palette.items()} == {
        "ink-chimney": "#1c1512",
        "paper-eggnog": "#fdf3e1",
        "card-snow": "#ffffff",
        "red-holly": "#f4513f",
        "green-pine": "#3fa865",
        "gold-tinsel": "#f6b93b",
        "blue-frost": "#bfe0f0",
        "pink-candy": "#ff9eb1",
        "night-spruce": "#123f30",
        "text-berry": "#b4231b",
        "text-pine": "#1d6a3e",
    }
    assert all(color["role"] for color in palette.values())
    assert data["rules"]["verdict"] == ["icon", "word", "stamp-shape"]
    assert data["rules"]["outline"] == {"px": 3, "color": "ink-chimney"}
    assert data["fonts"]["body"]["axes"] == {"INFM": 0, "BNCE": 0}
    assert data["haptics"] == {
        "press": "light",
        "sticker-lift": "medium",
        "takeback-confirmed": "success",
        "refused": "warning",
    }
    times = data["durations"]
    assert {key: t["reduced"] for key, t in times.items() if t["reduced"]} == {
        "hold-confirm": 600,
        "peel-off": 200,
        "toast-stay": 4000,
        "success-cursor": 1400,
    }
    assert times["hold-confirm"]["ms"] == 600
    assert times["reveal-move"]["px"] == 14
    assert times["reveal-stagger"]["cap"] == 6
    assert times["header-pill"]["scrollPx"] == 24


def check(root):
    return subprocess.run(
        [sys.executable, "-B", "-I", "scripts/gen_tokens.py", "--check"],
        cwd=root,
        text=True,
        capture_output=True,
    )


def copy_project(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/gen_tokens.py", tmp_path / "scripts")
    shutil.copytree(ROOT / "design", tmp_path / "design")
    return tmp_path / "design/tokens.json"


def test_check_rejects_an_unknown_fill(tmp_path):
    result = check(ROOT)
    assert result.returncode == 0, result.stderr
    source = copy_project(tmp_path)
    data = json.loads(source.read_text())
    data["rules"]["fills"].append("missing-fill")
    source.write_text(json.dumps(data))
    result = check(tmp_path)
    assert result.returncode == 1
    assert "missing-fill" in result.stderr
