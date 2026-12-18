import XCTest
@testable import SayUncheese

final class RetryTests: XCTestCase {
    @MainActor
    func testReceiptRecoversAMissedRebuildAndAnnouncesItOnce() throws {
        var wall = WallState()
        let live = WallAnnouncements()
        for item in try events().prefix(29) { wall.apply(item) }
        _ = live.consume(wall)
        let receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        wall.reconcile(receipt)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertTrue(live.consume(wall).contains("c9, " + Words.stamp.rebuilt))
        wall.reconcile(receipt)
        XCTAssertTrue(live.consume(wall).isEmpty)
    }

    func testRetryReceiptUpdatesFailedTileWithoutAnotherRebuildEvent() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let line = #"{"seq":30,"name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"failed"}}"#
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
        let line = #"{"seq":30,"name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"failed"}}"#
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8)))
        let json = #"{"state":"done","cards":[{"card":"c1","state":"rebuilt"},{"card":"c2","state":"rebuilt"}]}"#
        wall.reconcile(try JSONDecoder().decode(Receipt.self, from: Data(json.utf8)))
        XCTAssertEqual(wall.tiles[0].state, .sent)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertEqual(wall.tiles[1].state, .rebuilt)
        XCTAssertFalse(wall.needsRetry)
    }
}
