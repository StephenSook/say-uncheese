import SwiftUI
import XCTest
@testable import SayUncheese

final class VerdictTests: XCTestCase {
    func testDemoLabels() {
        XCTAssertEqual(Verdict.sent.word, "Sent (demo)")
        XCTAssertEqual(Words.receipt.already_sent, "already sent (demo)")
    }

    @MainActor
    func testSentStampFitsOrWrapsOnNarrowCard() throws {
        // Allow for the wall and tile padding on a 320 point screen.
        let width: CGFloat = 320 - 2 * (18 + 13)
        let stamp = VerdictStamp(.sent, onWall: true).dynamicTypeSize(.accessibility5)
        func measure(_ proposed: CGFloat) throws -> CGSize {
            let renderer = ImageRenderer(content: stamp)
            renderer.proposedSize = ProposedViewSize(width: proposed, height: nil)
            let image = try XCTUnwrap(renderer.cgImage)
            return CGSize(width: image.width, height: image.height)
        }
        let narrow = try measure(width)
        let full = try measure(800)
        XCTAssertLessThanOrEqual(narrow.width, width)
        if full.width > width {
            XCTAssertGreaterThan(narrow.height, full.height)
        } else {
            XCTAssertEqual(narrow, full)
        }
    }

    func testAllMarks() {
        XCTAssertEqual(Verdict.allCases.map(\.word), [
            Words.stamp.cut, Words.stamp.denied, Words.stamp.refused, Words.stamp.not_cut,
            Words.stamp.not_denied, Words.stamp.allowed, Words.stamp.unchecked, Words.stamp.none_open,
            Words.stamp.sent, Words.stamp.rebuilt, Words.stamp.not_rebuilt,
            Words.stamp.unchanged, Words.stamp.changed, Words.wall.not_made, Words.wall.photo
        ])
        XCTAssertEqual(Verdict.allCases.map(\.shape), [
            .square, .circle, .ticket, .burst, .square, .circle, .circle, .square, .ticket, .burst, .square,
            .circle, .burst, .square, .square
        ])
        XCTAssertEqual(Verdict.press(false), Tokens.Duration.press)
    }

    func testReducedStampIsLanded() {
        XCTAssertEqual(Verdict.press(true), 0)
    }
}
