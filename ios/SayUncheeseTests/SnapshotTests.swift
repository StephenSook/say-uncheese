import SwiftUI
import XCTest
@testable import SayUncheese

final class SnapshotTests: XCTestCase {
    private let groups = [
        ["download.cut", "fetch.denied", "regrant.refused"],
        ["download.not_cut", "fetch.not_denied", "regrant.allowed"],
        ["download.none_open", "fetch.could_not_check"]
    ]

    func testExamplesCoverEveryVerdict() throws {
        let json = #"""
        {"state":"done","cards":[{"card":"c1","state":"failed"},
          {"card":"c7","template":"envelope-v1","state":"unchanged"},
          {"card":"c8","template":"tag-v1","state":"changed"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        var kinds = Set(ReceiptSummary(receipt).cards.compactMap(\.kind))
        for (index, facts) in groups.enumerated() {
            let wall = try example(index, facts)
            for tile in wall.tiles { kinds.formUnion(wall.stamps(for: tile)) }
            for check in wall.checks { kinds.formUnion(check.stamps.map(\.kind)) }
        }
        XCTAssertEqual(kinds, Set(Verdict.allCases))
    }

    @MainActor
    func testPhoneScreens() async throws {
        guard let raw = ProcessInfo.processInfo.environment["UNCHEESE_SNAPSHOT_DIR"],
              !raw.isEmpty, raw != "$(UNCHEESE_SNAPSHOT_DIR)" else { return }
        let folder = try SnapshotFolder(raw)
        try await folder.save("intro", GeometryReader { box in
            let side = min(box.size.width * 0.65, box.size.height * 0.54, 416)
            IntroView().frame(width: side, height: side)
                .position(x: box.size.width / 2, y: box.size.height / 2)
        }.background(Ink.blueFrost))
        try await folder.save("loader", PostmarkLoader(ready: {}, skip: {}))
        try await folder.save("draw", DrawView { _ in })
        for (index, facts) in groups.enumerated() {
            let wall = try example(index, facts)
            try await folder.save("wall-\(index)", wallScreen(wall))
        }
        var before = WallState()
        let log = try events()
        for event in log.prefix(while: { $0.name != "takeback.committed" }) { before.apply(event) }
        try await folder.save("wall-before", wallScreen(before))
        try await folder.save("hold-confirm", wallScreen(before, asking: true))
        var receipt = try JSONDecoder().decode(Receipt.self, from: fixture("receipt-done.json"))
        var wall = WallState()
        for event in log { wall.apply(event) }
        try await folder.save("wall-after", wallScreen(wall))
        // The first card stays sent. Also capture a slot that actually changes.
        try await folder.save("made", wallScreen(before, focus: "c2"))
        try await folder.save("rebuilt", wallScreen(wall, focus: "c2"))
        let sent = try XCTUnwrap(UIImage(data: fixture("sent.png")))
        for name in ["receipt-pass", "receipt-warning"] {
            try await folder.save(name, ReceiptView(summary: ReceiptSummary(receipt), checks: wall.checks,
                                                    retry: {}, tiles: wall.tiles, pictures: ["c1": sent]))
            receipt.pending = 1
        }
    }

    private func example(_ index: Int, _ facts: [String]) throws -> WallState {
        var wall = WallState()
        func apply(_ name: String, _ fields: [String: Any]) throws {
            let line: [String: Any] = ["seq": wall.lastSeq + 1, "time": Date().ISO8601Format(),
                                       "name": name, "data": fields]
            let data = try JSONSerialization.data(withJSONObject: line)
            wall.apply(try JSONDecoder().decode(WorkshopEvent.self, from: data))
        }
        try apply("workshop.ready", ["helpers": ["helper-1"]])
        try apply("card.queued", ["helper": "helper-1", "template": "foil-v1", "card": "c1", "picture": true])
        try apply("card.made", ["helper": "helper-1", "card": "c1"])
        if index == 0 {
            try apply("card.released", ["card": "c1", "recipient": "mock"])
            try apply("card.queued", ["helper": "helper-1", "template": "post-v1", "card": "c2", "picture": true])
        }
        try apply("takeback.committed", ["revision": 2])
        for fact in facts { try apply(fact, ["helper": "helper-1"]) }
        if index == 1 { try apply("card.rebuilt", ["card": "c2", "replaces": "c1"]) }
        if index == 2 { try apply("card.not_rebuilt", ["card": "c2", "replaces": "c1", "reason": "not_ready"]) }
        return wall
    }

    @MainActor
    private func wallScreen(_ wall: WallState, asking: Bool = false, focus: String? = nil) throws -> some View {
        // The renderer produced these PNGs from the test snowman and the clean recipes.
        let photo = try XCTUnwrap(UIImage(data: fixture("sticker.png")))
        let pictures = WallPicture()
        return ScrollViewReader { proxy in
            PillScroll(title: Words.wall.cards) {
                CardWall(wall: wall, sweeps: SweepQueue(), photo: photo, pictures: pictures,
                         retry: {}, open: { _ in }) { id in
                    let tile = try XCTUnwrap(wall.tiles.first { $0.pictureVersion == id })
                    let name = tile.state == .sent ? "sent" : String(tile.queue.template.dropLast(3))
                    let data = try fixture(name + ".png")
                    XCTAssertNotNil(UIImage(data: data))
                    return data
                }
                .padding(.horizontal, 20).padding(.bottom, 32)
            }
            .onAppear { if let focus { proxy.scrollTo(focus, anchor: .top) } }
        }
        .safeAreaInset(edge: .bottom) {
            if wall.complete {
                Button(Words.receipt.open) {}.buttonStyle(SnowButton(fill: Ink.blueFrost)).wallFooter()
            } else if wall.revision == nil {
                HoldButton(asking: asking, confirm: {}).wallFooter()
            }
        }
    }
}
