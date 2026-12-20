import UIKit
import XCTest
@testable import SayUncheese

final class WallPictureTests: XCTestCase {
    func testOnlyReleasedVersionsAndPlainItemsAreRequested() throws {
        var wall = WallState()
        let log = try events()
        for event in log.prefix(28) { wall.apply(event) }
        XCTAssertEqual(wall.tiles.compactMap(\.pictureVersion), ["c1", "c7", "c8"])
        for event in log.dropFirst(28) { wall.apply(event) }
        XCTAssertEqual(wall.tiles.compactMap(\.pictureVersion),
                       ["c1", "c9", "c10", "c11", "c12", "c13", "c7", "c8"])
        XCTAssertEqual(wall.tiles[1].label, "Card 2")
        XCTAssertFalse(wall.tiles[1].label.contains(wall.tiles[1].version))
        var tile = wall.tiles[1]
        for state in [WallState.Tile.State.queued, .fetching, .made, .notMade, .notRebuilt] {
            tile.state = state
            XCTAssertNil(tile.pictureVersion)
        }
        let unknown = WorkshopEvent.Queue(card: "c77", helper: "helper-1", template: "unknown", picture: false)
        XCTAssertNil(WallState.Tile(queue: unknown, number: 1, version: "c77").pictureVersion)
    }

    @MainActor
    func testRetryBudgetAndDrawingAfterFailure() async throws {
        var wall = WallState()
        for event in try events() { wall.apply(event) }
        let sent = wall.tiles[0]
        var requests = [String]()
        var waits = [Duration]()
        let image = await WallPicture.fetch(try XCTUnwrap(sent.pictureVersion), load: { id in
            requests.append(id)
            throw URLError(.timedOut)
        }, sleep: { waits.append($0) })
        XCTAssertEqual(requests, ["c1", "c1", "c1"])
        XCTAssertEqual(waits, [.seconds(2), .seconds(2)])
        XCTAssertNil(sent.visiblePicture(image, swapped: true))
        XCTAssertTrue(sent.showsSticker(picture: image))
        XCTAssertFalse(sent.drawing.isEmpty)
    }

    @MainActor
    func testDecodedPictureWaitsForSwapAndHidesSentSticker() async throws {
        var wall = WallState()
        for event in try events() { wall.apply(event) }
        var calls = 0
        let bytes = try fixture("foil.png")
        let image = await WallPicture.fetch("c9", load: { _ in
            calls += 1
            return calls == 1 ? Data() : bytes
        }, sleep: { _ in })
        XCTAssertEqual(calls, 2)
        XCTAssertNotNil(image)
        XCTAssertNil(wall.tiles[1].visiblePicture(image, swapped: false))
        XCTAssertNotNil(wall.tiles[1].visiblePicture(image, swapped: true))
        XCTAssertFalse(wall.tiles[0].showsSticker(picture: image))
    }

    @MainActor
    func testExpiryStopsDownloads() async {
        var calls = 0
        let image = await WallPicture.fetch("c1", load: { _ in
            calls += 1
            throw APIError(error: "expired", fix: nil, status: 403)
        }, sleep: { _ in XCTFail("unexpected retry") })
        XCTAssertNil(image)
        XCTAssertEqual(calls, 1)
    }
}
