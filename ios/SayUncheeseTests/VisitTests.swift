import XCTest
@testable import SayUncheese

final class VisitTests: XCTestCase {
    func testReceiptUsesReplacementResultsAndPlainComparisons() throws {
        let json = #"""
        {"state":"done","rows":[
          {"old_version_id":1,"replacement_version_id":9,"withdrawal_revision":2,"status":"passed"},
          {"old_version_id":2,"replacement_version_id":10,"withdrawal_revision":2,"status":"failed"}],
         "cards":[{"card":"c1","state":"failed"},{"card":"c2","state":"failed"},{"card":"c3","state":"failed"},
          {"card":"c7","template":"envelope-v1","state":"unchanged"},
          {"card":"c8","template":"tag-v1","state":"changed"},
          {"card":"c10","state":"not_rebuilt"},{"card":"c9","state":"rebuilt"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        XCTAssertEqual(ReceiptSummary(receipt).cards.map { $0.kind?.word },
                       ["Rebuilt", "Not rebuilt yet", "Not made", "Unchanged", "Changed"])
    }

    func testPlainItemsKeepTheirNamesAndHaveNoHelperStamps() throws {
        var wall = WallState()
        for event in try events() { wall.apply(event) }
        XCTAssertEqual(wall.tiles.map(\.label), (1...6).map { "Card \($0)" } + ["Envelope", "Tag"])
        XCTAssertEqual(wall.tiles.suffix(2).map(wall.stamps), [[], []])
        XCTAssertEqual(wall.tiles.suffix(2).map(\.sticker), [.none, .none])
        let json = #"""
        {"state":"done","cards":[{"card":"c1","state":"rebuilt"},
          {"card":"c7","template":"envelope-v1","state":"unchanged"},
          {"card":"c8","template":"tag-v1","state":"changed"}]}
        """#
        let receipt = try JSONDecoder().decode(Receipt.self, from: Data(json.utf8))
        XCTAssertEqual(ReceiptSummary(receipt).cards.map(\.label), ["Card 1", "Envelope", "Tag"])
    }
}
