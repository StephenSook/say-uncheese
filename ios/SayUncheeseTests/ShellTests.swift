import UIKit
import XCTest
@testable import SayUncheese

final class ShellTests: XCTestCase {
    @MainActor
    func testRegisteredFonts() {
        for name in ["ProtestRiot-Regular", "ShantellSans-Light"] {
            XCTAssertNotNil(UIFont(name: name, size: 17), name)
        }
    }

    func testHoldInstruction() {
        XCTAssertEqual(Words.hold.guide, "Hold to take it back")
    }

    func testShortLabels() {
        let labels = [
            Words.wall.cards, Words.wall.queued, Words.wall.fetching, Words.wall.made,
            Words.wall.none_unsent, Words.stamp.cut, Words.stamp.denied, Words.stamp.refused,
            Words.stamp.not_cut, Words.stamp.not_denied, Words.stamp.allowed, Words.stamp.unchecked,
            Words.stamp.none_open, Words.stamp.sent, Words.stamp.rebuilt, Words.stamp.not_rebuilt,
            Words.hold.confirm, Words.receipt.incomplete, Words.receipt.superseded,
            Words.receipt.unknown, Words.receipt.N, Words.receipt.K, Words.receipt.F,
            Words.receipt.pending, Words.receipt.unverified, Words.receipt.plus, Words.receipt.equals,
            Words.receipt.S, Words.receipt.U, Words.receipt.U_changed, Words.receipt.U_unknown,
            Words.loader.loading, Words.loader.ready, Words.loader.skip, Words.draw.label,
            Words.draw.clear, Words.draw.position, Words.common.takenBack, Words.common.retry
        ]
        for label in labels {
            XCTAssertTrue((1...3).contains(label.split(separator: " ").count), label)
        }
        XCTAssertEqual(Words.receipt.guide, "No helper started")
        XCTAssertEqual(Words.receipt.D, "Released after take-back (demo)")
        XCTAssertEqual(Words.draw.busy, "Workshop busy. Checking every 10 seconds.")
        XCTAssertEqual(Words.loader.guide, "Still loading. Skip?")
        XCTAssertEqual(Words.draw.guide, "Use the arrow keys to move. Hold Shift to draw.")
        XCTAssertEqual(Words.common.guide, "Counts do not add up")
    }
}
