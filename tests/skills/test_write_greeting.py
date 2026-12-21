import subprocess
import sys
from pathlib import Path

import pytest

from services.renderer_py.greetings import check
from tests.renderer.test_greetings import BAD, GOOD

SKILL = Path(__file__).resolve().parents[2] / "openclaw/skills/write-greeting"


def run(*args):
    return subprocess.run(
        [sys.executable, "-I", "-B", SKILL / "check_greeting.py", *args],
        capture_output=True,
        text=True,
    )


def test_sandbox_matches_host():
    for line in (*GOOD, *BAD):
        result = run("--text", line)
        fix = check(line)
        assert result.returncode == (2 if fix else 0), (line, result.stderr)
        assert result.stdout == (f"FIX: {fix}\n" if fix else "GREETING_OK\n")
        assert not result.stderr


@pytest.mark.parametrize("args", [[], ["--text"], ["--text", GOOD[0], "--text", GOOD[1]]])
def test_text_once(args):
    result = run(*args)
    assert result.returncode == 2
    assert result.stdout.startswith("FIX: ") and not result.stderr


def test_skill_documents_command():
    text = (SKILL / "SKILL.md").read_text()
    assert 'python3 -B check_greeting.py --text "<line>"' in text
    assert "GREETING_OK" in text and "FIX:" in text
