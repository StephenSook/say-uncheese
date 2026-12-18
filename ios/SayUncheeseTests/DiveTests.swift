import XCTest
@testable import SayUncheese

final class DiveTests: XCTestCase {
    func testDiveCentersAndCovers() {
        let plan = DivePlan(target: CGRect(x: 10, y: 30, width: 100, height: 200),
                            screen: CGSize(width: 400, height: 800), reduced: false)
        XCTAssertEqual(plan.zoom, 4.24, accuracy: 0.001)
        XCTAssertEqual(plan.dx, 140)
        XCTAssertEqual(plan.dy, 270)
        XCTAssertEqual(plan.duration, Tokens.Duration.introDive)
        XCTAssertEqual(plan.entrance, Tokens.Duration.introPageEntrance)
        XCTAssertEqual(plan.fade, Tokens.Duration.revealOpacity)
        XCTAssertEqual(plan.safety, Tokens.Duration.introDive + WebTiming.introSafety)
    }

    func testReducedOrEmptySkips() {
        for reduced in [false, true] {
            let plan = DivePlan(target: reduced ? CGRect(x: 0, y: 0, width: 10, height: 10) : .zero,
                                screen: CGSize(width: 400, height: 800), reduced: reduced)
            XCTAssertEqual(plan.duration, 0)
            XCTAssertEqual(plan.zoom, 1)
            XCTAssertEqual(plan.fade, 0)
        }
    }
}
