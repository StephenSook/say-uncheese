import XCTest
@testable import SayUncheese

final class VisitTests: XCTestCase {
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
