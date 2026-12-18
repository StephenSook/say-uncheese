"""check_prose goes red on each banned shape and green on clean prose."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_prose.py"


def check(tmp_path, text):
    f = tmp_path / "doc.md"
    f.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(f)], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "text",
    [
        "A pause \u2014 then more.",
        "Pages 3\u20135.",
        "She said \u201chi\u201d.",
        "It\u2019s fine.",
        "We leverage the cards.",
        "A seamless flow.",
        "It's worth noting the cards.",
    ],
)
def test_red_on_banned_shapes(tmp_path, text):
    assert check(tmp_path, text).returncode == 1


def test_green_on_clean_prose(tmp_path):
    assert check(tmp_path, 'Take your photo back. "Plain" quotes are fine.').returncode == 0


def test_code_fences_are_skipped(tmp_path):
    assert check(tmp_path, "```\nleverage \u2014 x\n```\nClean line.").returncode == 0


def test_repo_docs_are_clean():
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
