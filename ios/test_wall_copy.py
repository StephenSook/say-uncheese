"""Check the labels at the SwiftUI call sites."""

from scripts.check_words_parity import APP


def test_expired_visit_offers_only_a_local_restart():
    view = (APP / "Screens/WorkshopView.swift").read_text()
    expired = view.split("else if expired {")[1].split("else if let workshop")[0]
    assert "Text(Words.common.expired)" in expired
    assert "Button(Words.common.restart)" in expired
    assert expired.count("Button(") == 1
    assert "expired = false" in expired
    reset = view.split("func sessionExpired() {")[1].split("}")[0]
    for name in ("openRoom", "workshop", "receipt"):
        assert f"{name} = nil" in reset


def test_card_button_says_what_it_opens():
    source = (APP / "Screens/CardWall.swift").read_text()
    assert "open(OpenedCard(id: tile.version" in source
    assert ".accessibilityLabel(Words.native.openCard(tile.number))" in source
    assert r'"Open card \(card)"' in (APP / "Words.swift").read_text()


def test_pending_approvals_leave_the_hold_reachable():
    source = (APP / "Screens/WallView.swift").read_text()
    assert "HoldButton(confirm: withdraw)" in source
    assert ".sheet(" not in source
    assert source.index("ApprovalPrompt(request:") < source.index("CardWall(wall:")
    assert "retry(.hold)" in source
    assert "api.takeback(workshop)" in source


def test_empty_or_waiting_wall_reports_start_failure_without_hiding_the_hold():
    wall = (APP / "Screens/WallView.swift").read_text()
    assert "try await api.grant(workshop)" in wall
    inset = wall.split(".safeAreaInset(edge: .bottom) {")[1].split(".coordinateSpace")[0]
    assert "HoldButton(confirm: withdraw)" in inset
    assert "tiles" not in inset and "startFailed" not in inset
    assert "(wall.tiles.isEmpty || startFailed) && receipt == nil" in wall
    assert "Text(startFailed ? Words.receipt.incomplete : Words.loader.loading)" in wall


def test_hold_and_retries_share_the_gate_and_watch_for_late_commits():
    wall = (APP / "Screens/WallView.swift").read_text()
    assert ".task(id: wall.checking)" in wall
    assert wall.count("guard wall.beginRequest()") == 2
    assert "Text(Words.receipt.incomplete)" in wall
    assert "Button(Words.common.retry) { retry(.receipt) }" in wall


def test_each_pending_request_gets_a_paper_strip():
    wall, prompt = (APP / "Screens/WallView.swift").read_text().split("struct ApprovalPrompt:")
    assert "ForEach(wall.requests.filter { !decided.contains($0.id) })" in wall
    assert "VStack(spacing: 20)" in wall
    assert ".paper(Ink.cardSnow)" in prompt
    assert r'"\(helper) wants to fetch your picture"' in (APP / "Words.swift").read_text()


def test_approval_buttons_wrap_below_the_request():
    prompt = (APP / "Screens/WallView.swift").read_text().split("struct ApprovalPrompt:")[1]
    assert prompt.index("Words.native.approval(") < prompt.index("ViewThatFits(in: .horizontal)")
    assert "HStack(spacing: 12) { buttons }" in prompt
    assert "VStack(spacing: 12) { buttons }" in prompt
    assert "choice(Words.native.allow, Ink.goldTinsel, true)" in prompt
    assert "choice(Words.native.decline, Ink.cardSnow, false)" in prompt
    assert "minHeight: 44" in prompt
    assert ".fixedSize(horizontal: false, vertical: true)" in prompt


def test_grant_error_waits_for_evidence_before_offering_the_hold():
    wall = (APP / "Screens/WallView.swift").read_text()
    inset = wall.split(".safeAreaInset(edge: .bottom) {")[1].split(".coordinateSpace")[0]
    assert "if started," in inset
    assert "grant == .sent || wall.lastSeq > 0" in wall
    assert 'roomState == "granting"' in wall
    assert "try? await api.receipt(workshop)" in wall
    assert wall.index("if grant == .retry && !started {") < wall.index("case .receipt, .broken:")
    retry = wall.split("if grant == .retry && !started {")[1].split("} else")[0]
    assert "if wall.failure == .broken" in retry
    assert "attempt += 1" in retry
    assert "Text(Words.common.offline)" in retry
    assert "Button(Words.draw.make)" in retry
    assert "Words.loader.loading" not in retry


def test_failed_retry_reports_before_settle_and_keeps_listening():
    wall = (APP / "Screens/WallView.swift").read_text()
    stream = (APP / "API/EventStream.swift").read_text()
    lost = stream.split("catch Failure.takeback {")[1]
    assert "onLostReply()" in lost.split("return true")[0]
    assert wall.index("    status\n") < wall.index("ReceiptView(summary:")
    assert "onLostReply: {" in wall
    assert "if issue == .stuck && receipt != nil { return }" not in wall
    assert "receipt != nil && wall.failure != .takeback" in wall


def test_older_requests_cannot_unlock_a_newer_retry():
    wall = (APP / "Screens/WallView.swift").read_text()
    hold = wall.split("private func withdraw()")[1].split("private struct ApprovalPrompt")[0]
    assert "let owner = attempt" in hold
    assert "guard owner == attempt" in hold
    assert "if request != .follow && owner == attempt" in wall


def test_receipt_checks_use_live_stamps_between_numbers_and_cards():
    wall = (APP / "Screens/WallView.swift").read_text()
    receipt = (APP / "Screens/ReceiptView.swift").read_text()
    assert "checks: wall.checks" in wall
    middle = receipt.split("Text(check).font(.script)")[1].split("ForEach(summary.cards")[0]
    assert "if !checks.isEmpty" in middle
    assert "Text(Words.receipt.checks)" in middle
    assert "VerdictStamp(stamp.kind)" in middle
    assert ".accessibilityLabel(stamp.label)" in middle
    assert 'static let checks = "Checks"' in (APP / "Words.swift").read_text()
