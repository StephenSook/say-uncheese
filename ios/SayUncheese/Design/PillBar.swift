import SwiftUI

struct PillBar: View {
    let scroll: CGFloat
    @Environment(\.accessibilityReduceMotion) private var reduced

    nonisolated static func isPill(_ y: Double) -> Bool { y > WebTiming.pillThreshold }
    nonisolated static func duration(_ reduced: Bool) -> Double {
        reduced ? Tokens.ReducedDuration.headerPill : Tokens.Duration.headerPill
    }

    var body: some View {
        let pill = Self.isPill(scroll)
        let edge = RoundedRectangle(cornerRadius: pill ? 48 : 0)
        HStack(spacing: 9) {
            dash
            LayerArt(layers: CardArt.wordmark)
                .frame(width: 42, height: 42).rotationEffect(.degrees(-8))
            Text(Words.common.brand)
                .font(.custom("ProtestRiot-Regular", size: 26, relativeTo: .title2))
                .lineLimit(1).minimumScaleFactor(0.65).layoutPriority(1)
            dash
        }
        .padding(.vertical, 8).padding(.horizontal, 20)
        .background(Ink.paperEggnog, in: edge)
        .overlay(edge.strokeBorder(pill ? Ink.inkChimney : Color.clear, lineWidth: 3))
        .background(edge.fill(Ink.inkChimney).offset(x: 3, y: 3).opacity(pill ? 1 : 0))
        .containerRelativeFrame(.horizontal) { width, _ in width * (pill ? 0.86 : 0.94) }
        .animation(reduced ? nil : Tokens.TimingCurve.easeSnap(Self.duration(reduced)), value: pill)
    }

    private var dash: some View {
        Line().stroke(style: .init(lineWidth: 3, dash: [6, 2]))
            .frame(height: 1).padding(.horizontal, 6).accessibilityHidden(true)
    }
}

struct PillScroll<Content: View>: View {
    let title: String
    @ViewBuilder let content: () -> Content
    @ViewState private var scroll: CGFloat = 0

    var body: some View {
        VStack(spacing: 0) {
            PillBar(scroll: scroll).padding(.top, 7).zIndex(1)
            ScrollView {
                VStack(spacing: 0) {
                    let draw = title == Words.draw.label
                    HStack(spacing: 8) {
                        Text(title)
                            .font(.custom("ProtestRiot-Regular", size: draw ? 33 : 38, relativeTo: .largeTitle))
                            .multilineTextAlignment(.center)
                            .frame(maxWidth: .infinity)
                            .rotationEffect(.degrees(draw ? -2 : 0))
                            .accessibilityAddTraits(.isHeader)
                        if draw { Studio().frame(width: 77, height: 68) }
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, draw ? 8 : title == Words.receipt.title ? 24 : 14)
                    content()
                }
                .onGeometryChange(for: CGFloat.self) { box in
                    -box.frame(in: .scrollView).minY
                } action: { value in scroll = value }
            }
        }
        .background(Ink.paperEggnog.ignoresSafeArea())
    }
}
