import SwiftUI

extension HelperFact {
    var group: Substring { rawValue.prefix { $0 != "." } }

    var verdict: Verdict? {
        switch self {
        case .policy, .noneUnsent: nil
        case .cut: .cut
        case .noneOpen: .noneOpen
        case .notCut: .notCut
        case .denied: .denied
        case .notDenied: .notDenied
        case .fetchUnchecked, .regrantUnchecked: .unchecked
        case .refused: .refused
        case .allowed: .allowed
        }
    }
}

extension WallState {
    var needsRetry: Bool { !complete && tiles.contains { $0.state == .notRebuilt } }

    func stamps(for tile: Tile) -> [Verdict] {
        guard tile.queue.picture else { return [] }
        var kinds: [Verdict] = tile.sticker == .placed || tile.sticker == .kept ? [.photo] : []
        var routine: Verdict?
        for fact in facts[tile.queue.helper] ?? [] {
            if fact == .cut && tile.originalMade { continue }
            guard let kind = fact.verdict, kind != .noneOpen else { continue }
            if kind == .denied || kind == .refused {
                routine = kind
                continue
            }
            if kind == .cut || kind == .notCut,
               let target = stopped[tile.queue.helper], target != tile.id { continue }
            if !kinds.contains(kind) { kinds.append(kind) }
        }
        switch tile.state {
        case .sent: kinds.append(.sent)
        case .notMade where !kinds.contains(.cut) && !kinds.contains(.notCut):
            kinds.append(.notMade)
        case .rebuilt: kinds.append(.rebuilt)
        case .notRebuilt: kinds.append(.notRebuilt)
        default: if let routine { kinds.append(routine) }
        }
        return kinds
    }
}

@MainActor
final class WallAnnouncements {
    private struct Key: Hashable {
        let card: String
        let kind: Verdict
    }

    private var delivered = Set<Key>()
    private var interrupted = Set<Key>()
    private var pending: (key: Key, message: String)?

    nonisolated init() {}

    // Send one at a time. Read the current stamps again after each completion
    // so a queued verdict cannot outlive the attempt that produced it.
    func publish(_ wall: WallState, send: (String) -> Void) {
        guard pending == nil else { return }
        for tile in wall.tiles {
            for kind in wall.stamps(for: tile) {
                let key = Key(card: kind == .rebuilt ? tile.version : tile.id, kind: kind)
                guard !delivered.contains(key), !interrupted.contains(key) else { continue }
                let message = Words.native.verdict(tile.label, kind.wallWord)
                pending = (key, message)
                send(message)
                if pending != nil { return }
            }
        }
    }

    func finish(_ message: String, success: Bool) {
        guard let pending, pending.message == message else { return }
        if success { delivered.insert(pending.key) }
        else { interrupted.insert(pending.key) }
        self.pending = nil
    }

    func leave() {
        pending = nil
        interrupted.removeAll()
    }
}

extension WallState.Tile {
    var pictureVersion: String? {
        if plain != nil && !queue.picture { return version }
        guard queue.picture, state == .sent || state == .rebuilt else { return nil }
        return version
    }

    var helperDrawing: [CardLayer] {
        CardArt.helpers[queue.helper] ?? CardArt.helper
    }

    var drawing: [CardLayer] {
        switch queue.template {
        case "globe-v1", "foil-v1", "post-v1":
            CardArt.cards[String(queue.template.dropLast(3))] ?? CardArt.globe
        default: CardArt.globe
        }
    }

    func visiblePicture(_ image: UIImage?, swapped: Bool) -> UIImage? {
        guard pictureVersion != nil, state != .rebuilt || swapped else { return nil }
        return image
    }

    func showsSticker(picture: UIImage?) -> Bool {
        queue.picture && sticker != .none && !(state == .sent && picture != nil)
    }
}

@MainActor
final class WallPicture: ObservableObject {
    @Published var images = [String: UIImage]()
    private static let retrySeconds = 2

    static func fetch(_ version: String, load: @MainActor (String) async throws -> Data,
                      sleep: (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) async -> UIImage? {
        for attempt in 0...2 {
            guard !Task.isCancelled else { return nil }
            do {
                let data = try await load(version)
                if !Task.isCancelled, let image = UIImage(data: data) { return image }
            } catch let error as APIError where error.status == 401 || error.status == 403 {
                return nil
            } catch is CancellationError {
                return nil
            } catch {
                // Keep the drawing while the server finishes the card.
            }
            guard attempt < 2, !Task.isCancelled else { return nil }
            do { try await sleep(.seconds(retrySeconds)) } catch { return nil }
        }
        return nil
    }
}

struct CardWall: View {
    let wall: WallState
    let sweeps: SweepQueue
    let photo: UIImage?
    @ObservedObject var pictures: WallPicture
    let retry: () -> Void
    let open: (OpenedCard) -> Void
    let load: @MainActor (String) async throws -> Data
    @Environment(\.accessibilityReduceMotion) private var reduced

    nonisolated static func press(_ reduced: Bool) -> Double { Verdict.press(reduced) }

    var body: some View {
        let retry = wall.needsRetry ? self.retry : nil
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 272), spacing: 22)], spacing: 22) {
            ForEach(Array(wall.tiles.enumerated()), id: \.element.id) { index, tile in
                let colors = [Ink.blueFrost, Ink.pinkCandy, Ink.goldTinsel]
                CardTile(tile: tile, color: colors[index % 3], stamps: wall.stamps(for: tile),
                         start: sweeps.starts[tile.id], retry: retry, open: open,
                         photo: photo, artwork: tile.pictureVersion.flatMap { pictures.images[$0] })
            }
            ForEach(wall.helpers, id: \.self) { helper in
                if wall.facts[helper]?.contains(.noneUnsent) == true {
                    Text(helper + " " + Words.wall.none_unsent).padding().paper(Ink.cardSnow)
                }
            }
        }
        // Own each request outside the lazy grid. Scrolling must not restart the retry budget.
        .background {
            ForEach(wall.tiles.compactMap(\.pictureVersion), id: \.self) { version in
                Color.clear.task {
                    guard pictures.images[version] == nil else { return }
                    let image = await WallPicture.fetch(version, load: load)
                    if let image, !Task.isCancelled { pictures.images[version] = image }
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Words.wall.cards)
        .transaction { if Self.press(reduced) == 0 { $0.disablesAnimations = true } }
    }
}

struct CardTile: View {
    let tile: WallState.Tile
    let color: Color
    let stamps: [Verdict]
    let start: ContinuousClock.Instant?
    let retry: (() -> Void)?
    let open: (OpenedCard) -> Void
    let photo: UIImage?
    let artwork: UIImage?

    private var stage: String? {
        guard tile.queue.picture else { return nil }
        return switch tile.state {
        case .queued: Words.wall.queued
        case .fetching: Words.wall.fetching
        case .made: Words.wall.made
        default: nil
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            RebuildSweep(start: start) { swapped in
                let picture = tile.visiblePicture(artwork, swapped: swapped)
                GeometryReader { box in
                    let side = box.size.width
                    ZStack {
                        landscape
                        if let picture {
                            released(picture)
                                .frame(width: side * 0.9, height: side * 0.9)
                        } else if let plain = tile.plain {
                            PlainArt(item: plain).frame(height: side * 0.72)
                        } else {
                            LayerArt(layers: tile.drawing, card: true).frame(height: side * 0.9)
                        }
                        if tile.showsSticker(picture: picture) {
                            Sticker(state: tile.sticker, photo: photo).id(tile.sticker)
                        }
                    }
                    .frame(width: side, height: side)
                    .overlay(alignment: .topLeading) {
                        if !tile.queue.helper.isEmpty {
                            let size = min(side * 0.16, 56)
                            LayerArt(layers: tile.helperDrawing, scaleLines: true)
                                .frame(width: size, height: size)
                                .padding(.leading, side * 0.01)
                                .padding(.top, side * 0.02)
                        }
                    }
                    .overlay(alignment: .bottomTrailing) {
                        if let stage {
                            Text(stage).bold().padding(.horizontal, 11).padding(.vertical, 4)
                                .paper(Ink.paperEggnog, radius: 9).padding(10)
                                .allowsHitTesting(false)
                        }
                    }
                }
                .aspectRatio(1, contentMode: .fit)
            }
            .clipShape(RoundedRectangle(cornerRadius: 7))
            .paper(color, radius: 7)
            Text(tile.label).font(.custom("ShantellSans-Light", size: 16).bold())
            StampRows {
                ForEach(stamps, id: \.self) { VerdictStamp($0, onWall: true) }
            }
            if tile.state == .notRebuilt {
                if let reason = tile.reason { Text(reason) }
                if let retry { Button(Words.common.retry, action: retry) }
            }
        }
        .padding(13)
        .paper(Ink.cardSnow, radius: 11)
        .background(RoundedRectangle(cornerRadius: 11).fill(Ink.inkChimney).offset(x: 4, y: 5))
    }

    private func released(_ image: UIImage) -> some View {
        let edge = RoundedRectangle(cornerRadius: 5)
        return Image(uiImage: image).resizable().scaledToFit()
            .clipShape(edge)
            .overlay(edge.strokeBorder(Ink.inkChimney, lineWidth: 3))
            .accessibilityHidden(true)
            .overlay {
                if tile.plain == nil {
                    GeometryReader { box in
                        Button {
                            open(OpenedCard(id: tile.version, label: tile.label, image: image,
                                            target: box.frame(in: .named("wall"))))
                        } label: {
                            Color.clear.contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(Words.native.openCard(tile.number))
                    }
                }
            }
    }

    private var landscape: some View {
        Canvas { context, size in
            var hill = Path()
            hill.move(to: CGPoint(x: 0, y: size.height))
            hill.addCurve(to: CGPoint(x: size.width, y: size.height * 0.54),
                          control1: CGPoint(x: 0, y: size.height * 0.75),
                          control2: CGPoint(x: size.width * 0.45, y: size.height * 0.54))
            hill.addLine(to: CGPoint(x: size.width, y: size.height))
            context.fill(hill, with: .color(Ink.cardSnow))
            context.stroke(hill, with: .color(Ink.inkChimney), lineWidth: 3)
        }
        .accessibilityHidden(true)
    }
}

struct StampRows: Layout {
    private func layout(_ width: CGFloat, _ items: Subviews) -> ([CGPoint], CGFloat) {
        var points = [CGPoint]()
        var x: CGFloat = 0, y: CGFloat = 0, bottom: CGFloat = 0
        for item in items {
            let size = item.sizeThatFits(.init(width: width, height: nil))
            if x > 0 && x + size.width > width { x = 0; y = bottom + 9 }
            points.append(CGPoint(x: x, y: y))
            x += size.width + 9
            bottom = max(bottom, y + size.height)
        }
        return (points, bottom)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? subviews.map { $0.sizeThatFits(.unspecified).width }.max() ?? 0
        return CGSize(width: width, height: layout(width, subviews).1)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (item, offset) in zip(subviews, layout(bounds.width, subviews).0) {
            item.place(at: CGPoint(x: bounds.minX + offset.x, y: bounds.minY + offset.y),
                       proposal: .init(width: bounds.width, height: nil))
        }
    }
}
