import XCTest
@testable import SayUncheese
#if canImport(UIKit)
import UIKit
#endif

final class ScreenTests: XCTestCase {
    private func event(_ seq: Int, _ name: String, _ data: String) throws -> WorkshopEvent {
        let line = #"{"seq":\#(seq),"time":"\#(Date().ISO8601Format())","name":"\#(name)","data":\#(data)}"#
        return try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8))
    }

    func testRetryClearsAllHelperFactsLiveAndOnReplay() throws {
        var log = Array(try events().prefix(29))
        try log.append(contentsOf: [
            event(30, "download.not_cut", #"{"helper":"helper-1"}"#),
            event(31, "card.none_unsent", #"{"helper":"helper-1"}"#),
            event(32, "receipt.ready", #"{"status":"incomplete"}"#),
            event(33, "policy.loaded", #"{"helper":"helper-2"}"#),
            event(34, "download.cut", #"{"helper":"helper-2"}"#),
            event(35, "receipt.ready", #"{"status":"complete"}"#)
        ])
        var live = WallState()
        for item in log.prefix(32) { live.apply(item) }
        XCTAssertEqual(live.stamps(for: live.tiles[1]), [.notCut])
        live.apply(log[32])
        XCTAssertNil(live.receiptStatus)
        XCTAssertNil(live.facts["helper-1"])
        for item in log.suffix(2) { live.apply(item) }
        var replay = WallState()
        for item in log { replay.apply(item) }
        XCTAssertEqual(live, replay)
        XCTAssertEqual(live.stamps(for: live.tiles[0]), [.photo, .sent])
        XCTAssertEqual(live.stamps(for: live.tiles[1]), [])
        XCTAssertEqual(live.facts["helper-2"], [.policy, .cut])
        XCTAssertEqual(live.stamps(for: live.tiles[2]), [])
        XCTAssertEqual(live.receiptStatus, "complete")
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

    func testFailedRebuildFindsTheOriginalCard() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        guard let i = wall.tiles.firstIndex(where: { $0.state != .sent && $0.state != .rebuilt && $0.queue.picture })
        else { return XCTFail("no unsent picture card in the fixture prefix") }
        let original = wall.tiles[i].version
        wall.apply(try event(30, "takeback.committed", #"{"revision":9}"#))
        // The server's payload: the failed replacement's own ID, and the original card in replaces.
        wall.apply(try event(31, "card.not_rebuilt", #"{"card":"c90","replaces":"\#(original)","reason":"failed"}"#))
        XCTAssertEqual(wall.tiles[i].state, .notRebuilt)
        XCTAssertEqual(wall.tiles[i].version, original)
    }

    func testFailedRebuildNamingASentCardLeavesItSent() throws {
        var wall = WallState()
        for item in try events().prefix(2) { wall.apply(item) }
        wall.apply(try event(3, "card.released", #"{"card":"c1","recipient":"mock-recipient"}"#))
        wall.apply(try event(4, "takeback.committed", #"{"revision":2}"#))
        wall.apply(try event(5, "card.not_rebuilt", #"{"card":"c9","replaces":"c1","reason":"failed"}"#))
        XCTAssertEqual(wall.tiles.first?.state, .sent)
    }

    func testBadPayloadsDoNotBlockLaterEvents() throws {
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        let before = wall.tiles
        for (name, body) in [
            ("card.rebuilt", #"{"card":"c9"}"#),
            ("card.released", #"{"card":"c2"}"#),
            ("card.not_rebuilt", #"{"card":"c2","reason":"failed"}"#),
            ("receipt.ready", #"{"status":false}"#)
        ] {
            let next = wall.lastSeq + 1
            let item = try event(next, name, body)
            XCTAssertEqual(item.data, .unknown(name))
            wall.apply(item)
            XCTAssertEqual(wall.lastSeq, next)
            XCTAssertEqual(wall.tiles, before)
        }
        for item in try events().dropFirst(33) { wall.apply(item) }
        XCTAssertEqual(wall.tiles[1].state, .rebuilt)
        XCTAssertEqual(wall.tiles[1].version, "c9")
        XCTAssertEqual(wall.receiptStatus, "complete")
    }

    func testUnreadableEnvelopeFails() throws {
        let good: [String: Any] = ["seq": 1, "time": Date().ISO8601Format(), "name": "future"]
        for (field, invalid) in [("seq", [0, -1, 1.5, "1", true] as [Any]),
                                 ("time", [false, NSNull()]), ("name", [1, NSNull()])] {
            for value in invalid.map(Optional.some) + [nil] {
                var fields = good
                fields[field] = value
                let data = try JSONSerialization.data(withJSONObject: fields)
                XCTAssertThrowsError(try JSONDecoder().decode(WorkshopEvent.self, from: data), field)
            }
        }
    }

    func testBadTimeAdvancesWithoutApplyingPayload() throws {
        var wall = WallState()
        let now = Date().ISO8601Format()
        let impossible = now.prefix(5) + "02-31" + now.dropFirst(10)
        let invalid = ["", "invalid", now + "junk", String(impossible)]
        for time in invalid {
            let fields: [String: Any] = ["seq": wall.lastSeq + 1, "time": time,
                "name": "takeback.committed", "data": ["revision": 2]]
            let data = try JSONSerialization.data(withJSONObject: fields)
            let item = try JSONDecoder().decode(WorkshopEvent.self, from: data)
            XCTAssertEqual(item.data, .unknown("takeback.committed"))
            wall.apply(item)
        }
        XCTAssertNil(wall.revision)
        XCTAssertEqual(wall.lastSeq, invalid.count)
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
