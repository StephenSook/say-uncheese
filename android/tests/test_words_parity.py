"""Exercise the same words gate used by the Android build."""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_words_parity_android import literals

ROOT = Path(__file__).resolve().parents[2]


def check(root):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            ROOT / "scripts/check_words_parity_android.py",
            "--root",
            root,
        ],
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize(
    "change",
    ["drift", "missing", "literal", "description", "variable", "new_screen", "duplicate", "extra"],
)
def test_words(tmp_path, change):
    web = tmp_path / "web/src/c/words.ts"
    web.parent.mkdir(parents=True)
    web.write_text('export const words = { wall: { cards: "Cards", }, } as const;')
    ui = tmp_path / "android/app/src/main/java/app/sayuncheese/android/ui"
    ui.mkdir(parents=True)
    words = ui / "Words.kt"
    words.write_text('object Words { object wall { const val cards = "Cards" } }')
    screen = ui / "WallScreen.kt"
    screen.write_text("Label(Words.wall.cards)")
    result = check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "1 shared" in result.stdout
    if change == "drift":
        words.write_text(words.read_text().replace("Cards", "Card"))
    elif change == "missing":
        words.write_text(words.read_text().replace("cards", "other"))
    elif change == "extra":
        words.write_text(words.read_text().replace("cards =", 'extra = "Extra"\nconst val cards ='))
    elif change == "duplicate":
        web.write_text(web.read_text().replace("cards:", 'cards: "other", cards:'))
    elif change == "new_screen":
        (ui / "Other.kt").write_text('Text("Wrong")')
    else:
        screen.write_text(
            {
                "literal": 'Action(\n if (busy) Words.wall.cards else "Wrong")',
                "description": 'contentDescription = "Wrong"',
                "variable": 'val copy = "Wrong"\nLabel(copy)',
            }[change]
        )
    assert check(tmp_path).returncode == 1


@pytest.mark.parametrize("name", ["Summary.kt", "WallState.kt"])
def test_comma_before_a_quote_does_not_hide_copy(tmp_path, name):
    source = tmp_path / name
    source.write_text('when (state) {\n    "released", "sent" -> Words.stamp.sent\n}')
    assert list(literals(source)) == []
    source.write_text('listOf("Wrong", "")')
    assert list(literals(source)) == [f"{name}:1: move copy to Words.kt"]
