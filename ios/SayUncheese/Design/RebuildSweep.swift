import SwiftUI

struct SweepQueue {
    static let phases = [Tokens.Duration.rebuildWave, Tokens.Duration.rebuildHold, Tokens.Duration.rebuildReveal]
    private(set) var starts = [String: ContinuousClock.Instant]()
    private var next: ContinuousClock.Instant?

    mutating func enqueue(_ id: String, at now: ContinuousClock.Instant, reduced: Bool) {
        if reduced { self = SweepQueue(); return }
        guard starts[id] == nil else { return }
        let start = max(next ?? now, now)
        starts[id] = start
        next = start + .seconds(Tokens.Duration.rebuildStagger)
    }

    mutating func remove(_ id: String) { starts[id] = nil }
}

struct Wave: Shape {
    var snow = false
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: 0, y: 8))
        let curves = snow ? [(31,6,14,0),(65,5,48,12),(95,6,82,-2),(120,2,110,9)]
            : [(31,6,16,-3),(64,6,46,15),(95,6,82,-3),(120,5,108,0)]
        for (x, y, cx, cy) in curves {
            p.addQuadCurve(to: CGPoint(x: x, y: y), control: CGPoint(x: cx, y: cy))
        }
        p.addLine(to: CGPoint(x: 120, y: 120))
        p.addLine(to: CGPoint(x: 0, y: 120))
        p.closeSubpath()
        return p.applying(.init(scaleX: rect.width / 120, y: rect.height / 120))
    }
}

struct RebuildSweep<Face: View>: View {
    let start: ContinuousClock.Instant?
    @ViewBuilder let face: (Bool) -> Face
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var raised = false
    @ViewState private var swapped = false
    @ViewState private var revealed = false

    var body: some View {
        let schedule = reduced ? nil : start
        face(schedule == nil || swapped)
            .overlay {
                if schedule != nil {
                    GeometryReader { box in
                        Wave().fill(Ink.redHolly)
                            .overlay(Wave().stroke(Ink.inkChimney.opacity(0.16), lineWidth: 5))
                            .frame(height: box.size.height * 1.15)
                            .offset(y: raised ? -0.15 * box.size.height : box.size.height)
                            .opacity(revealed ? 0 : 1)
                    }
                    .clipped().allowsHitTesting(false).accessibilityHidden(true)
                }
            }
            .task(id: schedule) {
                guard let schedule else { return }
                let wave = SweepQueue.phases[0], hold = SweepQueue.phases[1], reveal = SweepQueue.phases[2]
                let swap = schedule + .seconds(wave)
                let drain = swap + .seconds(hold)
                do {
                    try await Task.sleep(until: schedule, clock: .continuous)
                    if ContinuousClock.now < swap {
                        withAnimation(Tokens.TimingCurve.easeWipe(wave)) { raised = true }
                        try await Task.sleep(until: swap, clock: .continuous)
                    }
                    raised = true
                    swapped = true
                    try await Task.sleep(until: drain, clock: .continuous)
                    withAnimation(ContinuousClock.now < drain + .seconds(reveal) ? Tokens.TimingCurve.easeExit(reveal) : nil) {
                        revealed = true
                    }
                } catch { return }
            }
    }
}
