"""Exercise the copy rules in an isolated component tree."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def check(root):
    return subprocess.run(
        [sys.executable, "-B", "-I", "scripts/check_ui_words.py"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def test_components_pass():
    result = check(ROOT)
    assert result.returncode == 0, result.stderr
    assert "files checked" in result.stdout


@pytest.mark.parametrize(
    "entry, inline, error",
    [
        ('long: "One two three four",', "", "label"),
        ('long: "One two three four (demo)",', "", "label"),
        ('long: "One two three (test)",', "", "label"),
        ('busy: "' + "a" * 91 + '",', "", "guide"),
        ('guide: "Again.",', "", "duplicate"),
        ('guideMore: "A\\u2014B",', "", "parse"),
        ('dash: "A\u2014B",', "", "banned"),
        ('word: "Simply",', "", "banned"),
        ("bad: unknown,", "", "parse"),
        ("", 'el.textContent = "Hi"', "inline"),
        ("", "el.ariaLabel = 'Hi'", "inline"),
        ("", 'el.setAttribute("aria-label",\n "Hi")', "inline"),
        ("", "el.title = `Hi`", "inline"),
        ("", 'el.innerText = "Hi"', "inline"),
    ],
)
def test_bad_copy(tmp_path, entry, inline, error):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/check_ui_words.py", tmp_path / "scripts")
    folder = tmp_path / "web/src/c"
    folder.mkdir(parents=True)
    words = ROOT / "web/src/c/words.ts"
    original = words.read_text()
    marker = "draw: {"
    assert original.count(marker) == 1
    target = folder / "words.ts"
    target.write_text(original)
    component = folder / "sample.ts"
    component.write_text('el.textContent = "";')
    assert check(tmp_path).returncode == 0
    target.write_text(original.replace(marker, marker + entry))
    component.write_text(inline)
    result = check(tmp_path)
    assert result.returncode == 1
    assert error in result.stderr


@pytest.mark.parametrize(
    "screen, value, error",
    [
        ("judge", "a" * 91, "guide"),
        ("draw", "One two three four", "label"),
    ],
)
def test_limit_lines_are_sentences_only_on_the_judge_page(tmp_path, screen, value, error):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/check_ui_words.py", tmp_path / "scripts")
    folder = tmp_path / "web/src/c"
    folder.mkdir(parents=True)
    (folder / "sample.ts").write_text('el.textContent = "";')
    original = (ROOT / "web/src/c/words.ts").read_text()
    marker = f"{screen}: {{"
    assert original.count(marker) == 1
    entry = f'limitLoaded: "{value}",'
    if screen == "judge":
        lines = original.splitlines()
        old = next(line for line in lines if line.strip().startswith("limitLoaded:"))
        changed = original.replace(old, "    " + entry)
    else:
        changed = original.replace(marker, marker + entry)
    assert changed != original
    (folder / "words.ts").write_text(changed)
    result = check(tmp_path)
    assert result.returncode == 1
    assert error in result.stderr
