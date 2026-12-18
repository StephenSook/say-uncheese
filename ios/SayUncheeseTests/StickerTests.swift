import XCTest
@testable import SayUncheese

final class StickerTests: XCTestCase {
    func testPlan() throws {
        var wall = WallState()
        for item in try events().prefix(28) { wall.apply(item) }
        XCTAssertEqual(wall.tiles[0].sticker, .kept)
        XCTAssertEqual(wall.tiles[1].sticker, .placed)
        XCTAssertEqual(wall.tiles.last?.sticker, StickerState.none)
        wall.apply(try events()[28])
        XCTAssertEqual(wall.tiles[0].sticker, .kept)
        XCTAssertEqual(wall.tiles[1].sticker, .peeled)
        XCTAssertEqual(StickerState.placed.duration(false), Tokens.Duration.stickerOn)
        XCTAssertEqual(StickerState.peeled.duration(false), Tokens.Duration.peelOff)
    }

    func testStillPeelOnlyFades() {
        XCTAssertEqual(StickerState.placed.duration(true), 0)
        XCTAssertEqual(StickerState.peeled.duration(true), Tokens.ReducedDuration.peelOff)
        XCTAssertFalse(StickerState.peeled.moves(true))
        XCTAssertFalse(StickerState.kept.moves(false))
    }
}
