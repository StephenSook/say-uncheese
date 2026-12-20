import XCTest
@testable import SayUncheese

final class DrawingTests: XCTestCase {
    func testInkAndKeyboard() {
        var drawing = Drawing()
        drawing.move(dx: 1, dy: 0, draw: true)
        XCTAssertEqual(drawing.position.x, 264)
        XCTAssertFalse(drawing.path(side: 512).isEmpty)
        for _ in 0..<40 { drawing.move(dx: -1, dy: 0, draw: false) }
        XCTAssertEqual(drawing.position.x, 0)
        XCTAssertEqual(drawing.strokes.count, 1)
        XCTAssertEqual(BoilMark.frame(elapsed: Tokens.Duration.marksBoil, reduced: false), 1)
        XCTAssertEqual(BoilMark.trace(false), Tokens.Duration.drawIn)
    }

    func testReducedInkIsStatic() {
        XCTAssertEqual(BoilMark.frame(elapsed: Tokens.Duration.marksBoil, reduced: true), 0)
        XCTAssertEqual(BoilMark.trace(true), 0)
        let dot = Drawing(strokes: [[.zero]])
        XCTAssertFalse(dot.path(side: 512).isEmpty)
    }
}
