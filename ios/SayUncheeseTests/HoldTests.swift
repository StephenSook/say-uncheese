import XCTest
@testable import SayUncheese

final class HoldTests: XCTestCase {
    func testEarlyReleaseCancels() {
        var hold = HoldState()
        hold.begin()
        hold.advance(elapsed: 0.59, haptic: { XCTFail() }, confirm: { XCTFail() })
        hold.cancel()
        hold.advance(elapsed: 0.6, haptic: { XCTFail() }, confirm: { XCTFail() })
    }

    func testThresholdAndSingleHaptic() {
        var hold = HoldState()
        var taps = 0
        var confirmations = 0
        hold.begin()
        for elapsed in [0.6, 0.7] {
            hold.advance(elapsed: elapsed, haptic: { taps += 1 }, confirm: { confirmations += 1 })
            XCTAssertEqual(taps, 1)
            XCTAssertEqual(confirmations, 1)
        }
    }

    func testVoiceOver() {
        var hold = HoldState()
        var taps = 0
        var confirmations = 0
        hold.ask()
        hold.cancel()
        hold.accept(haptic: { XCTFail() }, confirm: { XCTFail() })
        hold.ask()
        hold.accept(haptic: { taps += 1 }, confirm: { confirmations += 1 })
        XCTAssertEqual(taps, 1)
        XCTAssertEqual(confirmations, 1)
    }

    func testHeadlines() throws {
        var receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        for (status, word) in [
            ("complete", "Taken back"), ("already_taken_back", "Taken back"),
            ("no_helpers", "Taken back"), ("incomplete", "Not finished"),
            ("superseded", "Replaced"), ("future", "Unknown")
        ] {
            receipt.takeback = status
            let summary = ReceiptSummary(receipt)
            XCTAssertEqual(summary.headline, word)
            XCTAssertEqual(summary.retry, status == "incomplete")
            let detail = status == "no_helpers" ? "No helper started" : status == "future" ? status : nil
            XCTAssertEqual(summary.guide, detail)
        }
    }

    func testNumbersAndShare() throws {
        var receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        let complete = ReceiptSummary(receipt)
        XCTAssertEqual(complete.counts.map(\.value), [5, 5, 0, 1, 0, 0])
        XCTAssertFalse(try XCTUnwrap(complete.share).contains("Pending"))
        XCTAssertEqual(complete.counts.map(\.label), [
            "Cards affected", "Rebuilt clean", "Not rebuilt",
            "Already sent (demo)", "Other items unchanged", "Released after take-back (demo)",
        ])
        // The ledger rule: K + F + pending + unverified = N.
        receipt.N = 8
        receipt.pending = 2
        receipt.unverified = 1
        let summary = ReceiptSummary(receipt)
        XCTAssertEqual(summary.counts.map(\.value), [8, 5, 0, 2, 1, 1, 0, 0])
        XCTAssertTrue(try XCTUnwrap(summary.share).contains("Unverified: 1"))
    }

    func testMismatch() throws {
        var receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        var pendingOnly = receipt
        pendingOnly.pending = 1
        XCTAssertEqual(ReceiptSummary(pendingOnly).problem, "Counts do not add up")
        receipt.K = 0
        let summary = ReceiptSummary(receipt)
        XCTAssertEqual(summary.problem, "Counts do not add up")
        XCTAssertTrue(summary.counts.isEmpty)
        XCTAssertNil(summary.share)
        let ready = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-ready.json"))
        // A receipt with missing counts is invalid: "Not finished", never "Taken back" (C6, same as the web).
        XCTAssertEqual(ReceiptSummary(ready).headline, "Not finished")
        XCTAssertNil(ReceiptSummary(ready).share)
    }

    func testChangedAndUncheckedItemsShowWhenPresent() throws {
        var receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        XCTAssertFalse(ReceiptSummary(receipt).counts.map(\.label).contains("Other items changed"))
        receipt.U_changed = 1
        receipt.U_unknown = 2
        let labels = ReceiptSummary(receipt).counts.map(\.label)
        XCTAssertTrue(labels.contains("Other items changed"))
        XCTAssertTrue(labels.contains("Other items unchecked"))
    }
}
