import SwiftUI

struct DivePlan {
    let dx, dy, zoom: CGFloat
    let duration, entrance, fade, safety: Double

    init(target: CGRect, screen: CGSize, reduced: Bool) {
        let play = !reduced && !target.isEmpty && screen.width > 0 && screen.height > 0
        dx = play ? screen.width / 2 - target.midX : 0
        dy = play ? screen.height / 2 - target.midY : 0
        zoom = play ? 1.06 * max(screen.width / target.width, screen.height / target.height) : 1
        duration = play ? Tokens.Duration.introDive : 0
        entrance = play ? Tokens.Duration.introPageEntrance : 0
        fade = play ? Tokens.Duration.revealOpacity : 0
        safety = play ? duration + WebTiming.introSafety : 0
    }
}

struct WindowDive<Portal: View, Main: View>: View {
    let target: CGRect?
    @ViewBuilder let portal: () -> Portal
    @ViewBuilder let main: () -> Main
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.scenePhase) private var scene
    @ViewState private var zoom = false
    @ViewState private var entering = false
    @ViewState private var done = false

    var body: some View {
        GeometryReader { box in
            let size = box.size
            let rect = target ?? CGRect(x: size.width * 0.15, y: size.height * 0.29,
                                        width: size.width * 0.7, height: size.height * 0.34)
            let plan = DivePlan(target: rect, screen: size, reduced: reduced)
            let playing = !done && plan.duration > 0
            ZStack {
                if playing {
                    portal()
                        .frame(width: rect.width, height: rect.height)
                        .scaleEffect(zoom ? plan.zoom : 1)
                        .position(x: rect.midX + (zoom ? plan.dx : 0), y: rect.midY + (zoom ? plan.dy : 0))
                        .accessibilityHidden(true)
                }
                main()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(Ink.paperEggnog)
                    .opacity(entering || !playing ? 1 : 0)
                    .offset(y: entering || !playing ? 0 : 16)
                    .allowsHitTesting(!playing).accessibilityHidden(playing)
                if playing {
                    Button(Words.loader.skip, action: finish)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom).padding()
                        .keyboardShortcut(.cancelAction)
                        .accessibilityAction(.escape, finish)
                        .background(Color.clear.contentShape(Rectangle()).onTapGesture(perform: finish))
                }
            }
            .frame(width: size.width, height: size.height)
            .clipped()
            .task(id: playing) {
                guard playing else { finish(); return }
                withAnimation(Tokens.TimingCurve.easeDive(plan.duration)) { zoom = true }
                do {
                    try await Task.sleep(for: .seconds(plan.entrance))
                    withAnimation(Tokens.TimingCurve.easeSnap(plan.fade)) { entering = true }
                    try await Task.sleep(for: .seconds(plan.duration - plan.entrance))
                    finish()
                } catch { return }
            }
            .task(id: playing) {
                guard playing else { return }
                do { try await Task.sleep(for: .seconds(plan.safety)) } catch { return }
                finish()
            }
            .onChange(of: scene) { _, phase in if phase == .background { finish() } }
        }
    }

    private func finish() {
        guard !done else { return }
        done = true
        UIAccessibility.post(notification: .screenChanged, argument: nil)
    }
}

struct IntroView: View {
    static let duration = Tokens.Duration.introDive

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: "envelope.fill").accessibilityHidden(true)
            Text(Words.native.title).multilineTextAlignment(.center).accessibilityAddTraits(.isHeader)
            BoilMark(kind: .snowflake).frame(width: 48)
        }
        .font(.display)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .paper(Ink.redHolly, radius: 38)
        .padding(7).paper(Ink.goldTinsel, radius: 44)
        .rotationEffect(.degrees(-8))
    }
}

struct OpenedCard {
    let id: String
    let image: UIImage
    let target: CGRect
}

struct CardDetail: View {
    let card: OpenedCard
    let close: () -> Void

    var body: some View {
        WindowDive(target: card.target) {
            Image(uiImage: card.image).resizable().scaledToFill().clipped()
        } main: {
            VStack {
                Text(card.id).font(.display).accessibilityAddTraits(.isHeader)
                Image(uiImage: card.image).resizable().scaledToFit().accessibilityLabel(card.id)
                Button(action: close) { Image(systemName: "xmark.circle.fill") }
                    .accessibilityLabel(Words.native.close)
                    .keyboardShortcut(.cancelAction)
            }
            .padding()
            .accessibilityAction(.escape, close)
        }
    }
}
