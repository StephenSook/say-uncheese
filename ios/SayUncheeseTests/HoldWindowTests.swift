import XCTest
@testable import SayUncheese

final class HoldWindowTests: XCTestCase {
    func testTapExpiryAndThreshold() {
        XCTAssertTrue(HoldState.offersConfirm(after: WebTiming.tapLimit.nextDown))
        XCTAssertFalse(HoldState.offersConfirm(after: WebTiming.tapLimit))
        XCTAssertTrue(HoldState.canAccept(after: WebTiming.confirmWindow.nextDown))
        XCTAssertFalse(HoldState.canAccept(after: WebTiming.confirmWindow))
        XCTAssertEqual(HoldState.ring(Tokens.Duration.holdConfirm, reduced: false), 1)
    }

    func testStillRingUsesQuartersWithoutShorteningHold() {
        let elapsed = Tokens.Duration.holdConfirm * 0.4
        XCTAssertEqual(HoldState.ring(elapsed, reduced: true), 0.25)
        XCTAssertEqual(HoldState.ring(elapsed, reduced: false), 0.4, accuracy: 0.001)
    }
}
