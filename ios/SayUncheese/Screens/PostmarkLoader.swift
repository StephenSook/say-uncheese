import SwiftUI

struct LoadProgress {
    static let fonts = ["ProtestRiot-Regular", "ShantellSans-Variable"]
    private var received = Set<Int>()
    private(set) var usable = Set<Int>()
    private(set) var stalled = false
    private(set) var skipped = false
    let timeout = WebTiming.loaderStall

    var ready: Bool { usable.count == Self.fonts.count }
    var ended: Bool { ready || skipped }
    var percent: Int { ready ? 100 : min(99, 100 * received.count / Self.fonts.count) }
    var label: String { ready ? Words.loader.ready : stalled ? Words.loader.guide : Words.loader.loading }

    func fade(_ reduced: Bool) -> Double {
        reduced ? Tokens.ReducedDuration.counterRoll : Tokens.Duration.counterRoll
    }

    mutating func read(_ id: Int) { if !ended { received.insert(id) } }
    mutating func decode(_ id: Int) {
        guard !ended && received.contains(id) else { return }
        usable.insert(id)
        if ready { stalled = false }
    }
    mutating func skip() { if !ended { skipped = true } }
    mutating func stall() { if !ended { stalled = true } }
    mutating func retry() {
        guard !ended else { return }
        received = usable
        stalled = false
    }
}

struct PostmarkLoader: View {
    let ready: () -> Void
    let skip: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var state = LoadProgress()
    @ViewState private var attempt = 0

    var body: some View {
        GeometryReader { box in
            let size = max(48, min(128, min(box.size.width, box.size.height) * 0.13))
            VStack(alignment: .trailing) {
                Text(String(state.percent))
                    .font(.custom("ProtestRiot-Regular", fixedSize: size))
                    .frame(width: 1.9 * size, height: 1.9 * size)
                    .background(Ink.pinkCandy, in: Circle())
                    .overlay {
                        Circle().strokeBorder(lineWidth: 3)
                        Circle().strokeBorder(lineWidth: 3).padding(5)
                        VStack {
                            flourish(size)
                            Spacer()
                            flourish(size)
                        }.padding(.vertical, size * 0.2)
                    }
                    .rotationEffect(.degrees(9))
                    .opacity(0.62 + 0.38 * Double(state.percent) / 100)
                    .animation(reduced ? nil : Tokens.TimingCurve.easeSnap(state.fade(reduced)), value: state.percent)
                    .accessibilityRepresentation {
                        ProgressView(value: Double(state.percent), total: 100) { Text(Words.loader.loading) }
                    }
                    .padding(.top, box.size.height * 0.07)
                Spacer()
                ViewThatFits {
                    HStack { controls }
                    VStack { controls }
                }
            }
            .padding(.horizontal, box.size.width * 0.06).padding(.bottom, 20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background {
            GeometryReader { box in
                let side = min(box.size.width * 0.65, box.size.height * 0.54, 416)
                IntroView().frame(width: side, height: side)
                    .position(x: box.size.width / 2, y: box.size.height / 2)
            }
            .background(Ink.blueFrost.ignoresSafeArea())
        }
        .task(id: attempt) { await load() }
        .task(id: attempt) {
            do { try await Task.sleep(for: .seconds(state.timeout)) } catch { return }
            state.stall()
        }
        .onChange(of: state.label) { _, label in AccessibilityNotification.Announcement(label).post() }
    }

    private func flourish(_ size: CGFloat) -> some View {
        Ellipse().stroke(lineWidth: 3).frame(width: size * 0.87, height: size * 0.17)
    }

    @ViewBuilder private var controls: some View {
        Text(state.label).accessibilityAddTraits(.isHeader)
        Spacer()
        if state.stalled {
            Button(Words.common.retry) { state.retry(); attempt += 1 }
        }
        Button(Words.loader.skip) {
            guard !state.ended else { return }
            state.skip()
            skip()
        }
    }

    private func load() async {
        for (id, name) in LoadProgress.fonts.enumerated() where !state.usable.contains(id) {
            guard let url = Bundle.main.url(forResource: name, withExtension: "ttf") else {
                state.stall()
                continue
            }
            do {
                let data = try await Self.bytes(url)
                guard !Task.isCancelled && !state.ended else { return }
                state.read(id)
                guard let provider = CGDataProvider(data: data as CFData), CGFont(provider) != nil else {
                    state.stall()
                    continue
                }
                state.decode(id)
            } catch {
                if !Task.isCancelled { state.stall() }
            }
        }
        if state.ready && !Task.isCancelled { ready() }
    }

    @concurrent private static func bytes(_ url: URL) async throws -> Data {
        try Data(contentsOf: url)
    }
}
