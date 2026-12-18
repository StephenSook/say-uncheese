import XCTest
@testable import SayUncheese

final class CardWallTests: XCTestCase {
    func testStampsAndLiveDeduplication() throws {
        var wall = WallState()
        var live = WallAnnouncements()
        var messages = [String]()
        for item in try events() {
            wall.apply(item)
            messages += live.consume(wall)
        }
        XCTAssertEqual(messages.filter { $0 == Words.stamp.cut }.count, 1)
        XCTAssertEqual(messages.filter { $0 == Words.stamp.rebuilt }.count, 5)
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.cut, .denied, .refused, .rebuilt])
        XCTAssertTrue(live.consume(wall).isEmpty)
        XCTAssertEqual(CardWall.press(false), Tokens.Duration.press)
    }

    func testReducedWallRetainsFailureAndRetry() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let line = #"{"seq":30,"name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"not_ready"}}"#
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8)))
        XCTAssertEqual(wall.tiles[1].reason, "not ready")
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.notRebuilt])
        XCTAssertTrue(wall.needsRetry)
        XCTAssertEqual(CardWall.press(true), 0)
    }
}
