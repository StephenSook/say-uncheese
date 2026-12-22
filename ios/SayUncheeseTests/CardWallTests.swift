import XCTest
@testable import SayUncheese

extension WallAnnouncements {
    func deliver(_ wall: WallState) -> [String] {
        var messages = [String]()
        publish(wall) { message in
            messages.append(message)
            finish(message, success: true)
        }
        return messages
    }
}

final class CardWallTests: XCTestCase {
    func testTileUsesItsHelpersDrawing() {
        for (id, drawing) in [("helper-1", CardArt.helper), ("helper-2", CardArt.penguin),
                              ("helper-3", CardArt.reindeer), ("unknown", CardArt.helper)] {
            let queue = WorkshopEvent.Queue(card: "c1", helper: id, template: "foil-v1", picture: true)
            let tile = WallState.Tile(queue: queue, number: 1, version: queue.card)
            XCTAssertEqual(tile.helperDrawing.map(\.path), drawing.map(\.path))
        }
    }

    @MainActor
    func testInterruptedSpeechRetriesOnReturn() throws {
        var wall = WallState()
        let log = try events()
        for item in log.prefix(15) { wall.apply(item) }
        let live = WallAnnouncements()
        XCTAssertEqual(live.deliver(wall), ["Card 1, Has your photo"])
        wall.apply(log[15])
        var messages = [String]()
        let sent = "Card 1, " + Words.receipt.S
        func show() { live.publish(wall) { messages.append($0) } }
        show()
        show()
        XCTAssertEqual(messages, [sent])
        live.finish("unrelated", success: true)
        show()
        XCTAssertEqual(messages, [sent])
        live.leave()
        live.finish(sent, success: true)
        show()
        XCTAssertEqual(messages, [sent, sent])
        live.finish(sent, success: false)
        show()
        XCTAssertEqual(messages, [sent, sent])
        live.leave()
        show()
        XCTAssertEqual(messages, [sent, sent, sent])
        live.finish(sent, success: true)
        live.leave()
        show()
        XCTAssertEqual(messages, [sent, sent, sent])
    }

    @MainActor
    func testStampsAndLiveDeduplication() throws {
        var wall = WallState()
        let live = WallAnnouncements()
        var messages = [String]()
        for item in try events() {
            wall.apply(item)
            messages += live.deliver(wall)
        }
        let cuts = messages.filter { $0.contains(Words.stamp.cut) }
        XCTAssertTrue(cuts.isEmpty)
        XCTAssertEqual(messages.filter { $0.contains(Words.stamp.rebuilt) }.count, 5)
        XCTAssertTrue(messages.contains("Card 2, " + Words.stamp.rebuilt))
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.rebuilt])
        var returning = WallState()
        for item in try events() {
            returning.apply(item)
            XCTAssertTrue(live.deliver(returning).isEmpty)
        }
        XCTAssertEqual(CardWall.press(false), Tokens.Duration.press)
    }

    func testReducedWallRetainsFailureAndRetry() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        for (reason, expected) in [("not_ready", "Not ready"), ("failed", nil), ("try_again_LATER", "Try again LATER")] {
            let data = try testEvent(wall.lastSeq + 1, "card.not_rebuilt",
                                     ["card": "c9", "replaces": "c2", "reason": reason])
            wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: data))
            XCTAssertEqual(wall.tiles[1].reason, expected)
            XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.notRebuilt])
            XCTAssertTrue(wall.needsRetry)
        }
        XCTAssertEqual(CardWall.press(true), 0)
    }

    @MainActor
    func testVisitsShareOnlyTheSameWorkshopsHistory() throws {
        var wall = WallState()
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let firstVisit = workshop.announcements
        let secondVisit = workshop.announcements
        for item in try events().prefix(16) { wall.apply(item) }
        XCTAssertEqual(firstVisit.deliver(wall), ["Card 1, Has your photo", "Card 1, " + Words.receipt.S])
        XCTAssertTrue(secondVisit.deliver(wall).isEmpty)
        let otherWorkshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json")).announcements
        XCTAssertEqual(otherWorkshop.deliver(wall), ["Card 1, Has your photo", "Card 1, " + Words.receipt.S])
    }
}
