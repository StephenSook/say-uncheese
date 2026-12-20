"""Check the SwiftUI screen composition that carries the web copy."""

from scripts.check_words_parity import APP


def screen(name):
    return (APP / "Screens" / f"{name}.swift").read_text()


def test_one_heading_per_page_and_none_on_the_sticky_brand():
    bar, page = (APP / "Design/PillBar.swift").read_text().split("struct PillScroll")
    assert ".isHeader" not in bar
    assert "Words.common.brand" in bar and "CardArt.wordmark" in bar
    assert page.count(".isHeader") == 1 and "Text(title)" in page
    assert screen("DrawView").count("PillScroll(title: Words.draw.label)") == 1
    wall = screen("WallView")
    assert wall.count("PillScroll(title: Words.wall.cards)") == 1
    assert screen("ReceiptView").count("PillScroll(title: Words.receipt.title)") == 1
    assert ".accessibilityHidden(opened != nil || showingReceipt)" in wall
    for name in ("WallView", "DrawView", "ReceiptView"):
        assert ".isHeader" not in screen(name)


def test_hold_copy_and_red_button():
    hold = screen("HoldButton")
    assert 'static let guide = "Hold to take it back"' in (APP / "Words.swift").read_text()
    assert "Text(Words.hold.guide)" in hold
    assert ".accessibilityLabel(Words.hold.guide)" in hold
    assert ".workshopButton(Ink.redHolly" in hold


def test_draw_and_intro_use_the_same_generated_scene():
    assert "Studio(" in (APP / "Design/PillBar.swift").read_text()
    assert "Studio(" in screen("IntroView")
    draw = screen("DrawView")
    assert "SnowButton(fill: Ink.cardSnow)" in draw
    assert "SnowButton(fill: Ink.redHolly" in draw
    assert "Ink.blueFrost" in draw and "Ink.goldTinsel" in draw


def test_receipt_opens_from_the_wall_and_uses_the_workshop_band():
    wall = screen("WallView")
    assert "Button(Words.receipt.open)" in wall
    assert "SnowButton(fill: Ink.blueFrost)" in wall
    receipt = screen("ReceiptView")
    assert ".background(Ink.greenPine)" in receipt
    assert "GridRow" in receipt


def test_tile_and_detail_use_the_public_label():
    tile = screen("CardWall").split("struct CardTile:")[1]
    detail = screen("IntroView").split("struct CardDetail:")[1]
    assert "Text(tile.label)" in tile
    assert "Text(tile.version)" not in tile and "Text(tile.id)" not in tile
    assert "card.id" not in detail
    assert "PillScroll(title: card.label)" in detail
    assert "label: tile.label" in tile


def test_tile_draws_the_fallback_until_the_picture_can_replace_it():
    source = screen("CardWall")
    assert "tile.pictureVersion" in source
    assert "tile.visiblePicture(" in source
    assert "if let picture" in source and "LayerArt(" in source
    assert "CardArt.cards" in source
    assert "Sticker(state: tile.sticker, photo: photo)" in source
    assert ".aspectRatio(1, contentMode: .fit)" in source


def test_snapshot_pair_uses_the_renderer_fixtures():
    snapshots = (APP.parent / "SayUncheeseTests/SnapshotTests.swift").read_text()
    for name in ("wall-before", "wall-after", "draw", "receipt-pass"):
        assert f'"{name}"' in snapshots
    assert "fixture(" in snapshots and ".png" in snapshots


def test_receipt_can_reopen_sent_cards_without_another_download():
    receipt = screen("ReceiptView")
    assert "Words.native.openCard(" in receipt
    assert "tile.state == .sent" in receipt
    assert "pictures[tile.version]" in receipt
    assert "api.card(" not in receipt
