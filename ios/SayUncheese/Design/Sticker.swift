import SwiftUI

enum StickerState {
    case none, placed, peeled, kept

    func duration(_ reduced: Bool) -> Double {
        switch self {
        case .placed: reduced ? Tokens.ReducedDuration.stickerOn : Tokens.Duration.stickerOn
        case .peeled: reduced ? Tokens.ReducedDuration.peelOff : Tokens.Duration.peelOff
        default: 0
        }
    }

    func moves(_ reduced: Bool) -> Bool { !reduced && duration(reduced) > 0 }
}

struct Sticker: View {
    let state: StickerState
    let photo: UIImage?
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var reveal: CGFloat = 0
    @ViewState private var lift: CGFloat = 0
    @ViewState private var gone = false
    @ViewState private var finished = false

    var body: some View {
        GeometryReader { proxy in
            let size = proxy.size
            let width = size.width * 0.38
            let height = width * 1.25
            let moving = state.moves(reduced)
            let placing = state == .placed && moving
            let angle = moving ? lift : 0
            ZStack(alignment: .topTrailing) {
                if state == .peeled && reduced && finished {
                    Text(Words.common.takenBack).padding(6).paper(Ink.paperEggnog, radius: 2)
                        .rotationEffect(.degrees(7))
                } else if state != .none && !(finished && state == .peeled) {
                    ZStack(alignment: .top) {
                        Ink.cardSnow.paper(Ink.cardSnow, radius: 3)
                            .overlay {
                                ZStack {
                                    if let photo {
                                        Image(uiImage: photo).resizable().scaledToFill()
                                    } else {
                                        Ink.blueFrost
                                        Circle().fill(Ink.pinkCandy).scaleEffect(0.48).offset(y: -height * 0.07)
                                    }
                                }
                                .frame(width: width * 0.86, height: height * 0.73)
                                .clipped().border(Ink.inkChimney, width: 3)
                                .offset(y: -height * 0.065)
                            }
                            .mask(alignment: .top) { Rectangle().frame(height: placing ? height * reveal : height) }
                        if placing {
                            LinearGradient(colors: [Ink.goldTinsel, Ink.paperEggnog, Ink.cardSnow],
                                           startPoint: .topLeading, endPoint: .bottom)
                                .frame(height: height * (1 - reveal))
                                .paper(Ink.cardSnow, radius: 4)
                                .offset(x: width * 0.1 * (1 - reveal), y: height * (2 * reveal - 1))
                                .opacity(reveal == 1 ? 0 : 1)
                        }
                    }
                    .frame(width: width, height: height, alignment: .top)
                    .shadow(color: Ink.inkChimney, radius: 0, x: 3, y: 4)
                    .rotation3DEffect(.degrees(32 * angle), axis: (1, 0, 0))
                    .scaleEffect(1 + 0.12 * angle)
                    .rotationEffect(.degrees(gone && moving ? 32 : -4 - 6 * angle))
                    .offset(x: gone && moving ? width * 0.6 : 0, y: gone && moving ? -1.3 * height : 0)
                    .opacity(gone ? 0 : 1)
                    .accessibilityHidden(true)
                }
            }
            .frame(width: width, height: height, alignment: .top)
            .offset(x: size.width * 0.31, y: size.height * 0.24)
        }
        .allowsHitTesting(false)
        .task(id: reduced) {
            let duration = state.duration(reduced)
            if state == .placed {
                withAnimation(reduced ? nil : Tokens.TimingCurve.easeSnap(duration)) { reveal = 1 }
            } else if state == .peeled && !finished {
                let first = reduced ? 0 : duration * 0.32
                if first > 0 {
                    withAnimation(Tokens.TimingCurve.easeDive(first)) { lift = 1 }
                    do { try await Task.sleep(for: .seconds(first)) } catch { return }
                }
                let rest = duration - first
                withAnimation(reduced ? .linear(duration: rest) : Tokens.TimingCurve.easeDive(rest)) {
                    lift = 0
                    gone = true
                }
                do { try await Task.sleep(for: .seconds(rest)) } catch { return }
                finished = true
            }
        }
    }
}
