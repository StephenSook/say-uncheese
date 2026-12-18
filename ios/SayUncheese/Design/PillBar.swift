import SwiftUI

struct PillBar: View {
    let title: String
    let scroll: CGFloat
    @Environment(\.accessibilityReduceMotion) private var reduced

    nonisolated static func isPill(_ y: Double) -> Bool { y > WebTiming.pillThreshold }
    nonisolated static func duration(_ reduced: Bool) -> Double {
        reduced ? Tokens.ReducedDuration.headerPill : Tokens.Duration.headerPill
    }

    var body: some View {
        let pill = Self.isPill(scroll)
        let edge = RoundedRectangle(cornerRadius: pill ? 48 : 0)
        Text(title).font(.display).multilineTextAlignment(.center)
            .accessibilityAddTraits(.isHeader)
            .padding(10).frame(maxWidth: .infinity)
            .background(Ink.paperEggnog, in: edge)
            .overlay(edge.strokeBorder(pill ? Ink.inkChimney : Ink.paperEggnog, lineWidth: 3))
            .background(edge.fill(Ink.inkChimney).offset(x: 3, y: 3).opacity(pill ? 1 : 0))
            .containerRelativeFrame(.horizontal) { width, _ in pill ? width * 0.92 : width }
            .animation(reduced ? nil : Tokens.TimingCurve.easeSnap(Self.duration(reduced)), value: pill)
    }
}

struct PillScroll<Content: View>: View {
    let title: String
    @ViewBuilder let content: () -> Content
    @ViewState private var scroll: CGFloat = 0

    var body: some View {
        VStack(spacing: 0) {
            PillBar(title: title, scroll: scroll).zIndex(1)
            ScrollView {
                content()
                    .onGeometryChange(for: CGFloat.self) { box in
                        -box.frame(in: .scrollView).minY
                    } action: { value in scroll = value }
            }
        }
    }
}
