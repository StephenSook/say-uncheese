import XCTest
@testable import SayUncheese

final class ReceiptTests: XCTestCase {
    func testCheckAndRoll() throws {
        var model = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        XCTAssertEqual(ReceiptSummary(model).check, "5 + 0 = 5")
        model.pending = 2
        model.unverified = 1
        model.N = 8
        let summary = ReceiptSummary(model)
        XCTAssertEqual(summary.check, "5 + 0 + 2 + 1 = 8")
        XCTAssertEqual(summary.cards.first?.kind, .sent)
        XCTAssertEqual(summary.cards.last?.kind, .rebuilt)
        let elapsed = Tokens.Duration.counterStagger + Tokens.Duration.counterRoll / 2
        XCTAssertEqual(ReceiptRoll.number(8, row: 1, elapsed: elapsed, reduced: false), 4)
        model.K = Int.max
        XCTAssertNil(ReceiptSummary(model).check)
        XCTAssertEqual(ReceiptSummary(model).problem, Words.common.guide)
    }

    func testReducedUsesFinalTotals() {
        XCTAssertEqual(ReceiptRoll.number(8, row: 3, elapsed: 0, reduced: true), 8)
    }
}
