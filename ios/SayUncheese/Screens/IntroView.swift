import SwiftUI

struct IntroView: View {
    static let duration = Tokens.Duration.introDive
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var landed = false
    let finish: () -> Void

    var body: some View {
        VStack(spacing: 42) {
            VStack(spacing: 8) {
                Image(systemName: "envelope.fill").accessibilityHidden(true)
                Text("Say Uncheese").multilineTextAlignment(.center)
                    .accessibilityAddTraits(.isHeader)
                Image(systemName: "snowflake").accessibilityHidden(true)
            }
            .font(.display)
            .padding(24)
            .paper(Ink.redHolly, radius: 38)
            .padding(7)
            .paper(Ink.goldTinsel, radius: 44)
            .rotationEffect(.degrees(-8))
            .scaleEffect(landed || reduced ? 1 : 1.8)
            .opacity(landed || reduced ? 1 : 0)
            Button(Words.loader.skip, action: finish)
        }
        .padding(32)
        .task(id: reduced) {
            if !reduced {
                withAnimation(Tokens.TimingCurve.easeSnap(Tokens.Duration.revealMove)) {
                    landed = true
                }
                try? await Task.sleep(for: .seconds(Self.duration))
            }
            if !Task.isCancelled { finish() }
        }
    }
}
