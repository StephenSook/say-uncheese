import SwiftUI

struct SnowMotion {
    let filled: Bool
    let scale, fill, press, label: Double

    init(pressed: Bool, enabled: Bool, reduced: Bool) {
        filled = pressed && enabled
        scale = filled && !reduced ? 0.96 : 1
        fill = reduced ? 0 : filled ? Tokens.Duration.fillRise : Tokens.Duration.fillFall
        press = reduced ? Tokens.ReducedDuration.press : Tokens.Duration.press
        label = reduced ? Tokens.ReducedDuration.fillLabelDelay : Tokens.Duration.fillLabelDelay
    }
}

extension View {
    func workshopButton(_ fill: Color, enabled: Bool) -> some View {
        let edge = UnevenRoundedRectangle(topLeadingRadius: 14, bottomLeadingRadius: 10,
                                          bottomTrailingRadius: 15, topTrailingRadius: 11)
        return foregroundStyle(Ink.inkChimney)
            .background(enabled ? fill : Ink.paperEggnog, in: edge)
            .clipShape(edge)
            .overlay(edge.strokeBorder(Ink.inkChimney, style: .init(lineWidth: 3, dash: enabled ? [] : [6])))
            .background(edge.fill(Ink.inkChimney).offset(x: 4, y: 4))
    }

    func buttonLabel() -> some View {
        font(.custom("ProtestRiot-Regular", size: 22, relativeTo: .headline))
            .multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 17).padding(.vertical, 14)
            .frame(minWidth: 44, minHeight: 44)
    }
}

struct SnowButton: ButtonStyle {
    var fill = Ink.goldTinsel
    var icicles = false

    func makeBody(configuration: Configuration) -> some View {
        SnowLabel(configuration: configuration, fill: fill, icicles: icicles)
    }
}

private struct SnowLabel: View {
    let configuration: ButtonStyle.Configuration
    let fill: Color
    let icicles: Bool
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.isEnabled) private var enabled
    @ViewState private var origin = UnitPoint.center
    @ViewState private var size = CGSize.zero
    @ViewState private var count = Int.random(in: 3...5)

    var body: some View {
        let motion = SnowMotion(pressed: configuration.isPressed, enabled: enabled, reduced: reduced)
        configuration.label
            .buttonLabel()
            .background {
                GeometryReader { box in
                    let height = box.size.height
                    Wave(snow: true).fill(fill == Ink.cardSnow ? Ink.blueFrost : Ink.cardSnow)
                        .frame(height: height * 1.14)
                        .offset(y: motion.filled ? -height * 0.14 : height * 1.01)
                        .animation(!motion.filled && !reduced ? Tokens.TimingCurve.easeExit(motion.fill) : nil,
                                   value: motion.filled)
                        .onChange(of: box.size, initial: true) { _, value in size = value }
                }
                .scaleEffect(motion.filled || reduced ? 1 : 0.001, anchor: origin)
                .animation(reduced ? nil : motion.filled ? Tokens.TimingCurve.easeSnap(motion.fill)
                           : Tokens.TimingCurve.easeExit(motion.fill), value: motion.filled)
            }
            .workshopButton(fill, enabled: enabled)
            .background {
                if icicles {
                    GeometryReader { box in
                        ForEach(0..<count, id: \.self) { i in
                            Icicle().offset(x: box.size.width * (0.16 + CGFloat(i) * 0.66 / CGFloat(count - 1)),
                                            y: box.size.height - 2)
                        }
                    }.allowsHitTesting(false).accessibilityHidden(true)
                }
            }
            .contentShape(Rectangle())
            .simultaneousGesture(DragGesture(minimumDistance: 0).onChanged { drag in
                guard size.width > 0 && size.height > 0 && enabled else { return }
                origin = UnitPoint(x: drag.startLocation.x / size.width, y: drag.startLocation.y / size.height)
            })
            .scaleEffect(motion.scale)
            .animation(reduced ? nil : motion.filled ? Tokens.TimingCurve.easeSnap(motion.press)
                       : Tokens.TimingCurve.easeOvershoot(motion.press), value: motion.scale)
    }
}

private struct Icicle: View {
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var height = CGFloat.random(in: 9...16)
    @ViewState private var growing = false
    @ViewState private var dropping = false

    var body: some View {
        Capsule().fill(Ink.blueFrost)
            .overlay(Capsule().strokeBorder(Ink.inkChimney, lineWidth: 2))
            .frame(width: 10, height: height)
            .overlay(alignment: .bottom) {
                Ellipse().fill(Ink.blueFrost).overlay(Ellipse().stroke(Ink.inkChimney))
                    .frame(height: 7)
                    .scaleEffect(growing ? 1 : 0)
                    .offset(y: dropping ? 34 : 5)
                    .opacity(growing && !dropping && !reduced ? 1 : 0)
            }
            .task(id: reduced) {
                growing = false
                dropping = false
                guard !reduced else { return }
                do {
                    while !Task.isCancelled {
                        let rest = Double.random(in: WebTiming.icicleRestMin...WebTiming.icicleRestMax)
                        try await Task.sleep(for: .seconds(rest))
                        let grow = Double.random(in: WebTiming.icicleGrowMin...WebTiming.icicleGrowMax)
                        withAnimation(Tokens.TimingCurve.easeExit(grow)) { growing = true }
                        try await Task.sleep(for: .seconds(grow))
                        let fall = Tokens.Duration.fillFall
                        withAnimation(Tokens.TimingCurve.easeExit(fall)) { dropping = true }
                        try await Task.sleep(for: .seconds(fall))
                        growing = false
                        dropping = false
                    }
                } catch { return }
            }
    }
}
