"""Exercise the parity guard with deliberate mistakes in memory."""

import pytest

from scripts import check_words_parity
from scripts.check_words_parity import APP, compare, screen_errors, timing_errors


def test_missing_web_is_an_error(tmp_path, monkeypatch, capsys):
    assert (check_words_parity.ROOT / check_words_parity.WEB).is_file()
    monkeypatch.setattr(check_words_parity, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["check_words_parity.py"])
    monkeypatch.setattr("subprocess.check_output", lambda *a, **kw: pytest.fail("Read Git history"))
    assert check_words_parity.main() == 1
    assert check_words_parity.WEB in capsys.readouterr().err


def test_changed_or_missing_words():
    web = 'export const words = {\n  wall: {\n    cards: "Cards",\n  },\n} as const;'
    native = 'enum Words {\n    enum wall {\n        static let cards = "Cards"\n    }\n}'
    assert not compare(web, native)
    assert compare(web, native.replace("Cards", "Changed"))
    assert compare(web, native.replace("cards", "other"))


@pytest.mark.parametrize("sample", ['Text("Oops")', 'Button("Oops")', '.accessibilityHint("Oops")'])
def test_extra_copy(sample):
    assert not screen_errors("Screen.swift", "Text(Words.wall.cards)")
    assert screen_errors("Screen.swift", sample)


def test_receipt_share_format_lives_in_words():
    source = (APP / "Screens/ReceiptSummary.swift").read_text()
    assert screen_errors("ReceiptSummary.swift", r'"\($0.label): \($0.value)"')
    assert not screen_errors("ReceiptSummary.swift", source)
    assert "Words.native.count(" in source


@pytest.mark.parametrize(
    ("component", "timing"),
    [
        ("Design/VerdictStamp", "Tokens.Duration.press"),
        ("Design/Sticker", "Tokens.Duration.peelOff"),
        ("Design/RebuildSweep", "Tokens.Duration.rebuildWave"),
        ("Screens/CardWall", "Verdict.press(reduced)"),
        ("Screens/ReceiptView", "Tokens.Duration.counterRoll"),
        ("Screens/HoldButton", "Tokens.Duration.holdConfirm"),
        ("Design/BoilMark", "Tokens.Duration.marksBoil"),
        ("Screens/PostmarkLoader", "Tokens.Duration.counterRoll"),
        ("Screens/IntroView", "Tokens.Duration.introDive"),
        ("Design/SnowButton", "Tokens.Duration.fillRise"),
        ("Design/PillBar", "Tokens.Duration.headerPill"),
    ],
)
def test_typed_duration(component, timing):
    path = APP / (component + ".swift")
    source = path.read_text()
    assert timing in source
    assert not timing_errors(path.name, source)
    assert timing_errors(path.name, source.replace(timing, "0.123", 1))


@pytest.mark.parametrize(
    "line",
    [
        'Text("Visit https://example.org")',
        r'Text("Visit \"https://example.org\"") // "comment"',
        'static let fonts = ["ProtestRiot-Regular", "ShantellSans-Variable"]; Text("Oops")',
        'if ["IHDR"].contains(kind) { Text("Oops") }',
    ],
)
def test_comments_and_resources_do_not_hide_copy(line):
    assert not screen_errors("Screen.swift", 'Text(Words.wall.cards) // Text("ignored")')
    assert screen_errors("Screen.swift", line) == [
        "Screen.swift:1: move display copy to Words.swift"
    ]


def test_url_does_not_hide_timing():
    assert timing_errors("Screen.swift", 'let url = "https://example.org"; let delay = 1')


def test_broken_wall_uses_shared_words_and_reads_the_receipt():
    wall = (APP / "Screens/WallView.swift").read_text()
    assert "Text(Words.wall.broken)" in wall
    assert "Button(Words.common.retry) { retry(.recover) }" in wall
    assert "retry(.card)" in wall and "retry(.receipt)" in wall


def test_wall_listens_for_speech_completion():
    wall = (APP / "Screens/WallView.swift").read_text()
    assert "UIAccessibility.announcementDidFinishNotification" in wall
    assert "UIAccessibility.announcementWasSuccessfulUserInfoKey" in wall
    assert "UIAccessibility.announcementStringValueUserInfoKey" in wall
