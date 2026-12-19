import XCTest
@testable import SayUncheese

final class VerdictTests: XCTestCase {
    func testAllMarks() {
        XCTAssertEqual(Verdict.allCases.map(\.word), [
            Words.stamp.cut, Words.stamp.denied, Words.stamp.refused, Words.stamp.not_cut,
            Words.stamp.not_denied, Words.stamp.allowed, Words.stamp.unchecked, Words.stamp.none_open,
            Words.stamp.sent, Words.stamp.rebuilt, Words.stamp.not_rebuilt
        ])
        XCTAssertEqual(Verdict.allCases.map(\.shape), [
            .square, .circle, .ticket, .burst, .square, .circle, .circle, .square, .ticket, .burst, .square
        ])
        XCTAssertEqual(Verdict.press(false), Tokens.Duration.press)
    }

    func testReducedStampIsLanded() {
        XCTAssertEqual(Verdict.press(true), 0)
    }
}
