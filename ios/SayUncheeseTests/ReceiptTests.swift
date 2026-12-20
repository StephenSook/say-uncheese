import XCTest
@testable import SayUncheese

final class ReceiptTests: XCTestCase {
    func testMissingReplacementUsesTheRowUnlessTheCardHasAResult() throws {
        let rows: [[String: Any]] = ["passed", "failed", "pending", "unverified", "passed", "other"]
            .enumerated().map { index, status in
                ["old_version_id": index + 1, "replacement_version_id": index + 8,
                 "withdrawal_revision": 2, "status": status]
            }
        let cards = (1...7).map { ["card": "c\($0)", "state": "failed"] }
            + [["card": "c12", "state": "not_rebuilt"]]
        let data = try JSONSerialization.data(withJSONObject: ["state": "failed", "rows": rows, "cards": cards])
        let summary = ReceiptSummary(try JSONDecoder().decode(Receipt.self, from: data))
        XCTAssertEqual(summary.cards.map(\.kind), [.rebuilt, .notRebuilt, nil, nil, .notRebuilt, nil, .notMade])
        XCTAssertEqual(summary.cards.filter { $0.kind == nil }.map(\.detail),
                       [Words.receipt.pending, Words.receipt.unverified, Words.receipt.unknown])
    }

    func testNumberOnlyOriginalCardsAndKeepTheirStamps() throws {
        let cards = #"[{"card":"c7","state":"sent"},{"card":"c9","state":"rebuilt"},{"card":"c3","state":"not_rebuilt"}]"#
        let rows = #"[{"old_version_id":3,"replacement_version_id":9,"withdrawal_revision":2,"status":"failed"}]"#
        func summary(_ extra: String) throws -> ReceiptSummary {
            let json = #"{"state":"done","takeback":"complete","N":1,"K":0,"F":1,"pending":0,"unverified":0,"cards":\#(cards)\#(extra)}"#
            return ReceiptSummary(try JSONDecoder().decode(Receipt.self, from: Data(json.utf8)))
        }
        let wall = try summary(#","rows":\#(rows)"#)
        let all = try summary("")
        XCTAssertEqual(wall.cards.map(\.label), ["Card 1", "Card 2"])
        XCTAssertEqual(wall.cards.map(\.kind), [.sent, .notRebuilt])
        XCTAssertEqual(all.cards.map(\.label), ["Card 1", "Card 2", "Card 3"])
        XCTAssertNotNil(wall.share)
        XCTAssertEqual(wall.share, all.share)
    }

    func testRecoveryShowsWorkshopStateBeforeTakeback() throws {
        let ready = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-ready.json"))
        XCTAssertEqual(ReceiptSummary(ready).guide, ready.state)
    }

    func testMissingOrNullCountsCannotFinish() throws {
        for key in ["N", "K", "F", "pending", "unverified"] {
            for value: NSNull? in [nil, NSNull()] {
                var fields: [String: Any] = ["state": "done", "takeback": "complete",
                    "N": 1, "K": 1, "F": 0, "pending": 0, "unverified": 0]
                fields[key] = value
                let data = try JSONSerialization.data(withJSONObject: fields)
                let receipt = try JSONDecoder().decode(Receipt.self, from: data)
                XCTAssertEqual(ReceiptSummary(receipt).headline, Words.receipt.incomplete, key)
            }
        }
    }

    func testCompletionRequiresBalancedAndSettledCounts() throws {
        var model = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        for status in ["complete", "already_taken_back", "no_helpers"] {
            model.takeback = status
            model.N = 6
            for (pending, unverified) in [(0, 0), (1, 0), (0, 1)] {
                model.pending = pending
                model.unverified = unverified
                let summary = ReceiptSummary(model)
                XCTAssertEqual(summary.headline, Words.receipt.incomplete)
                XCTAssertTrue(summary.retry)
                XCTAssertEqual(summary.problem != nil, pending + unverified == 0)
            }
        }
    }

    func testCheckAndRoll() throws {
        var model = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        XCTAssertEqual(ReceiptSummary(model).check, "5 + 0 = 5")
        model.pending = 2
        model.unverified = 1
        model.N = 8
        let summary = ReceiptSummary(model)
        XCTAssertEqual(summary.check, "5 + 0 + 2 + 1 = 8")
        XCTAssertEqual(summary.cards.first?.kind, .sent)
        XCTAssertEqual(summary.cards.last?.kind, .sent)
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
