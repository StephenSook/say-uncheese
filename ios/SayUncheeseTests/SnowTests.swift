import XCTest
@testable import SayUncheese

final class SnowTests: XCTestCase {
    func testPressReleaseAndPill() {
        let down = SnowMotion(pressed: true, enabled: true, reduced: false)
        XCTAssertTrue(down.filled)
        XCTAssertEqual(down.scale, 0.96)
        XCTAssertEqual(down.fill, Tokens.Duration.fillRise)
        XCTAssertEqual(down.press, Tokens.Duration.press)
        XCTAssertEqual(down.label, Tokens.Duration.fillLabelDelay)
        let up = SnowMotion(pressed: false, enabled: true, reduced: false)
        XCTAssertEqual(up.fill, Tokens.Duration.fillFall)
        XCTAssertFalse(PillBar.isPill(WebTiming.pillThreshold))
        XCTAssertTrue(PillBar.isPill(WebTiming.pillThreshold.nextUp))
        XCTAssertEqual(PillBar.duration(false), Tokens.Duration.headerPill)
    }

    func testReducedOrDisabled() {
        let still = SnowMotion(pressed: true, enabled: true, reduced: true)
        XCTAssertEqual(still.scale, 1)
        XCTAssertEqual(still.fill + still.press + still.label, 0)
        XCTAssertTrue(still.filled)
        XCTAssertFalse(SnowMotion(pressed: true, enabled: false, reduced: false).filled)
        XCTAssertEqual(PillBar.duration(true), 0)
    }
}
