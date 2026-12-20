"""Only the web page has a saved run."""

from pathlib import Path

from scripts import check_ui_words, check_words_parity, check_words_parity_android


def test_judge_words_are_checked_only_on_web():
    source = (Path(__file__).resolve().parents[2] / "web/src/c/words.ts").read_text()
    assert 'title: "Three minutes"' in source
    check_ui_words.check_words(source)
    ios = check_words_parity.parse(source, False)
    android = check_words_parity_android.web_words(source)
    assert ios == android
    assert "judge.title" not in ios
    assert ios["receipt.S"] == "Already sent (demo)"
