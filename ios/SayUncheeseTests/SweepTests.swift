import XCTest
@testable import SayUncheese

final class SweepTests: XCTestCase {
    func testQueueSpacingSwapAndRelease() throws {
        var queue = SweepQueue()
        let now = ContinuousClock.now
        queue.enqueue("a", at: now, reduced: false)
        queue.enqueue("a", at: now, reduced: false)
        queue.enqueue("b", at: now, reduced: false)
        XCTAssertEqual(queue.starts["a"], now)
        XCTAssertEqual(queue.starts["b"], now + .seconds(Tokens.Duration.rebuildStagger))
        XCTAssertEqual(SweepQueue.phases, [Tokens.Duration.rebuildWave, Tokens.Duration.rebuildHold,
                                          Tokens.Duration.rebuildReveal])
        queue.remove("a")
        XCTAssertNil(queue.starts["a"])
    }

    func testReducedDrainsActiveAndQueued() {
        var queue = SweepQueue()
        queue.enqueue("a", at: .now, reduced: false)
        queue.enqueue("b", at: .now, reduced: true)
        XCTAssertTrue(queue.starts.isEmpty)
    }
}
