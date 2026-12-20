import XCTest
@testable import SayUncheese

final class RetryTests: XCTestCase {
    @MainActor
    func testReceiptRecoversAMissedRebuildAndAnnouncesItOnce() throws {
        var wall = WallState()
        let live = WallAnnouncements()
        for item in try events().prefix(29) { wall.apply(item) }
        _ = live.deliver(wall)
        let receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        wall.reconcile(receipt)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertTrue(live.deliver(wall).contains("Card 2, " + Words.stamp.rebuilt))
        wall.reconcile(receipt)
        XCTAssertTrue(live.deliver(wall).isEmpty)
    }

    func testNewestRowsReplaceOnlyKnownUnsentVersions() throws {
        func receipt(_ pairs: [(Int, Int)]) throws -> Receipt {
            let rows: [[String: Any]] = pairs.map { old, new in
                ["old_version_id": old, "replacement_version_id": new,
                 "withdrawal_revision": 2, "status": "passed"]
            }
            let cards = ["c1", "c2", "c3", "c14"].map { ["card": $0, "state": "rebuilt"] }
            let data = try JSONSerialization.data(withJSONObject: ["state": "done", "rows": rows, "cards": cards])
            return try JSONDecoder().decode(Receipt.self, from: data)
        }
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        for pairs in [[], [(2, 0)], [(2, -1)], [(2, 1)], [(2, 9), (3, 9)], [(2, 9), (2, 14)]] {
            let before = wall
            wall.reconcile(try receipt(pairs))
            XCTAssertEqual(wall.tiles.map(\.version), before.tiles.map(\.version))
            wall = before
        }
        wall.reconcile(try receipt([(2, 9)]))
        XCTAssertEqual(wall.tiles[1].version, "c9")
        wall.reconcile(try receipt([(1, 15), (2, 14)]))
        XCTAssertEqual(wall.tiles[0].version, "c1")
        XCTAssertEqual(wall.tiles[0].state, .sent)
        XCTAssertEqual(wall.tiles[1].version, "c14")
        XCTAssertEqual(wall.tiles[1].state, .rebuilt)
        XCTAssertEqual(wall.tiles[2].state, .made)
    }

    func testInvalidReplacementEventCannotCreateAPreview() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let data = try testEvent(30, "card.rebuilt", ["card": "c0", "replaces": "c2"])
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: data))
        XCTAssertEqual(wall.tiles[1].state, .made)
    }

    func testRetryReceiptUpdatesFailedTileWithoutAnotherRebuildEvent() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let line = #"{"seq":30,"time":"\#(Date().ISO8601Format())","name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"failed"}}"#
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8)))
        XCTAssertTrue(wall.needsRetry)
        let receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        XCTAssertEqual(ReceiptSummary(receipt).cards[1].kind, .rebuilt)
        wall.reconcile(receipt)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.rebuilt])
        XCTAssertNil(wall.tiles[1].reason)
        XCTAssertFalse(wall.needsRetry)
        XCTAssertEqual(wall.tiles.first?.state, .sent)
        XCTAssertEqual(wall.lastSeq, 30)
    }

    func testCardOnlyReceiptUsesTheFailedReplacementAndKeepsSentCards() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let line = #"{"seq":30,"time":"\#(Date().ISO8601Format())","name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"failed"}}"#
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8)))
        let json = #"{"state":"done","cards":[{"card":"c1","state":"rebuilt"},{"card":"c2","state":"rebuilt"}]}"#
        wall.reconcile(try JSONDecoder().decode(Receipt.self, from: Data(json.utf8)))
        XCTAssertEqual(wall.tiles[0].state, .sent)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertEqual(wall.tiles[1].state, .rebuilt)
        XCTAssertFalse(wall.needsRetry)
    }
}
