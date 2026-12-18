import XCTest
@testable import SayUncheese
#if canImport(UIKit)
import UIKit
#endif

final class ScreenTests: XCTestCase {
    private func event(_ seq: Int, _ name: String, _ data: String) throws -> WorkshopEvent {
        let line = #"{"seq":\#(seq),"name":"\#(name)","data":\#(data)}"#
        return try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8))
    }

    func testWall() throws {
        var wall = WallState()
        let log = try events()
        for item in log.prefix(12) { wall.apply(item) }
        XCTAssertEqual(wall.requests.map(\.helper), ["helper-1", "helper-2", "helper-3"])
        for item in log.dropFirst(12) { wall.apply(item) }
        XCTAssertTrue(wall.requests.isEmpty)
        XCTAssertEqual(wall.tiles.map(\.id), (1...8).map { "c\($0)" })
        XCTAssertEqual(wall.tiles.map(\.state),
                       [.sent, .rebuilt, .rebuilt, .rebuilt, .rebuilt, .rebuilt, .queued, .queued])
        XCTAssertEqual(wall.tiles.map(\.version), ["c1","c9","c10","c11","c12","c13","c7","c8"])
        XCTAssertEqual(wall.facts, ["helper-1": [.policy, .cut, .denied, .refused]])
        XCTAssertEqual(wall.receiptStatus, "complete")
        let before = wall
        for item in log { wall.apply(item) }
        XCTAssertEqual(wall, before)
    }

    func testSentOnEitherSideOfCommit() throws {
        for releaseFirst in [false, true] {
            var wall = WallState()
            for item in try events().prefix(2) { wall.apply(item) }
            wall.apply(try event(3, "download.cut", #"{"helper":"helper-1"}"#))
            XCTAssertTrue(wall.facts.isEmpty)
            let release = #"{"card":"c1","recipient":"mock-recipient"}"#
            let commit = #"{"revision":2}"#
            wall.apply(try event(4, releaseFirst ? "card.released" : "takeback.committed",
                                 releaseFirst ? release : commit))
            wall.apply(try event(5, releaseFirst ? "takeback.committed" : "card.released",
                                 releaseFirst ? commit : release))
            wall.apply(try event(6, "card.rebuilt", #"{"card":"c9","replaces":"c1"}"#))
            wall.apply(try event(7, "card.not_rebuilt", #"{"card":"c1","reason":"late"}"#))
            XCTAssertEqual(wall.tiles.first?.state, .sent)
            XCTAssertEqual(wall.tiles.first?.version, "c1")
        }
    }

    func testUnknownReplacementAndGap() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let before = wall.tiles
        wall.apply(try event(31, "card.released", #"{"card":"c2","recipient":"mock-recipient"}"#))
        wall.apply(try event(30, "card.rebuilt", #"{"card":"c20","replaces":"c100"}"#))
        wall.apply(try event(31, "future", #"{"card":"c2"}"#))
        wall.apply(try event(32, "card.fetching", #"{"card":"c2","helper":"helper-1"}"#))
        XCTAssertEqual(wall.tiles, before)
        XCTAssertEqual(wall.lastSeq, 32)
    }

    @MainActor
    func testIntroDuration() {
        XCTAssertLessThanOrEqual(IntroView.duration, 1.2)
    }

    #if canImport(UIKit)
    @MainActor
    func testDoodlePNG() throws {
        let png = try XCTUnwrap(Drawing.doodle.png())
        XCTAssertNotNil(UIImage(data: png))
        var offset = 8
        while offset < png.count {
            let length = Int(png[offset..<offset+4].reduce(UInt32(0)) { ($0 << 8) | UInt32($1) })
            let kind = String(decoding: png[offset+4..<offset+8], as: UTF8.self)
            XCTAssertTrue(["IHDR", "PLTE", "tRNS", "IDAT", "IEND"].contains(kind))
            offset += length + 12
        }
        XCTAssertEqual(offset, png.count)
    }
    #endif
}
