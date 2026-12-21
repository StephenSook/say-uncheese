import XCTest
@testable import SayUncheese

final class PostmarkTests: XCTestCase {
    func testDecodedProgressRetryAndSkip() {
        var state = LoadProgress()
        state.read(0)
        state.read(1)
        XCTAssertEqual(state.percent, 99)
        state.decode(0)
        state.stall()
        XCTAssertEqual(state.label, Words.loader.guide)
        state.retry()
        XCTAssertEqual(state.percent, 50)
        state.read(1)
        state.decode(1)
        XCTAssertEqual(state.percent, 100)
        XCTAssertEqual(state.label, Words.loader.ready)
        state.stall()
        XCTAssertFalse(state.stalled)
        XCTAssertEqual(state.timeout, WebTiming.loaderStall)
        XCTAssertEqual(state.fade(false), Tokens.Duration.counterRoll)
        var skipped = LoadProgress()
        skipped.skip()
        skipped.stall()
        XCTAssertFalse(skipped.stalled)
    }

    func testReducedDisablesFade() {
        XCTAssertEqual(LoadProgress().fade(true), 0)
    }
}
