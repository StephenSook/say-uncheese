import XCTest
@testable import SayUncheese

final class CardWallTests: XCTestCase {
    @MainActor
    func testStampsAndLiveDeduplication() throws {
        var wall = WallState()
        let live = WallAnnouncements()
        var messages = [String]()
        for item in try events() {
            wall.apply(item)
            messages += live.consume(wall)
        }
        let cuts = messages.filter { $0.contains(Words.stamp.cut) }
        XCTAssertEqual(cuts, ["c1, " + Words.stamp.cut, "c2, " + Words.stamp.cut, "c7, " + Words.stamp.cut])
        XCTAssertEqual(messages.filter { $0.contains(Words.stamp.rebuilt) }.count, 5)
        XCTAssertTrue(messages.contains("c9, " + Words.stamp.rebuilt))
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.cut, .denied, .refused, .rebuilt])
        var returning = WallState()
        for item in try events() {
            returning.apply(item)
            XCTAssertTrue(live.consume(returning).isEmpty)
        }
        XCTAssertEqual(CardWall.press(false), Tokens.Duration.press)
    }

    func testReducedWallRetainsFailureAndRetry() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let line = #"{"seq":30,"time":"\#(Date().ISO8601Format())","name":"card.not_rebuilt","data":{"card":"c9","replaces":"c2","reason":"not_ready"}}"#
        wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8)))
        XCTAssertEqual(wall.tiles[1].reason, "not ready")
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.notRebuilt])
        XCTAssertTrue(wall.needsRetry)
        XCTAssertEqual(CardWall.press(true), 0)
    }

    @MainActor
    func testVisitsShareOnlyTheSameWorkshopsHistory() throws {
        var wall = WallState()
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let firstVisit = workshop.announcements
        let secondVisit = workshop.announcements
        for item in try events().prefix(16) { wall.apply(item) }
        XCTAssertEqual(firstVisit.consume(wall), ["c1, " + Words.stamp.sent])
        XCTAssertTrue(secondVisit.consume(wall).isEmpty)
        let otherWorkshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json")).announcements
        XCTAssertEqual(otherWorkshop.consume(wall), ["c1, " + Words.stamp.sent])
    }
}
