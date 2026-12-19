"""Check the labels at the SwiftUI call sites."""

from scripts.check_words_parity import APP


def test_card_button_says_what_it_opens():
    source = (APP / "Screens/CardWall.swift").read_text()
    assert "open(OpenedCard(id: tile.version" in source
    assert ".accessibilityLabel(Words.native.openCard(tile.version))" in source
    assert r'"Open card \(card)"' in (APP / "Words.swift").read_text()


def test_pending_approvals_leave_the_hold_reachable():
    source = (APP / "Screens/WallView.swift").read_text()
    assert "HoldButton(confirm: withdraw)" in source
    assert ".sheet(" not in source
    assert source.index("ApprovalPrompt(request:") < source.index("CardWall(wall:")
    assert "retry(.hold)" in source
    assert "api.takeback(workshop)" in source
