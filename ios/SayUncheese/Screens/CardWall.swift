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

struct CardWall: View {
    let wall: WallState
    let sweeps: SweepQueue
    let retry: () -> Void
    let open: (OpenedCard) -> Void
    let load: (String) async throws -> Data
    @Environment(\.accessibilityReduceMotion) private var reduced

    nonisolated static func press(_ reduced: Bool) -> Double { Verdict.press(reduced) }

    var body: some View {
        let retry = wall.needsRetry ? self.retry : nil
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 272), spacing: 22)], spacing: 22) {
            ForEach(Array(wall.tiles.enumerated()), id: \.element.id) { index, tile in
                CardTile(tile: tile, pink: index % 2 == 1, stamps: wall.stamps(for: tile),
                         start: sweeps.starts[tile.id], retry: retry, open: open, load: load)
            }
            ForEach(wall.helpers, id: \.self) { helper in
                if wall.facts[helper]?.contains(.noneUnsent) == true {
                    Text(helper + " " + Words.wall.none_unsent).padding().paper(Ink.cardSnow)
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
    let pink: Bool
    let stamps: [Verdict]
    let start: ContinuousClock.Instant?
    let retry: (() -> Void)?
    let open: (OpenedCard) -> Void
    let load: (String) async throws -> Data
    @ViewState private var artwork: UIImage?

    private var stage: String? {
        switch tile.state {
        case .queued: Words.wall.queued
        case .fetching: Words.wall.fetching
        case .made: Words.wall.made
        default: nil
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            RebuildSweep(start: start) { swapped in
                ZStack(alignment: .topLeading) {
                    if let plain = tile.plain {
                        PlainArt(item: plain).frame(height: 132).frame(maxWidth: .infinity)
                    } else {
                        landscape
                    }
                    if let artwork, swapped {
                        Image(uiImage: artwork).resizable().scaledToFit()
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                            .accessibilityHidden(true)
                            .overlay {
                                GeometryReader { box in
                                    Button {
                                        open(OpenedCard(id: tile.version, image: artwork,
                                                        target: box.frame(in: .named("wall"))))
                                    } label: {
                                        Color.clear.contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel(Words.native.openCard(tile.number))
                                }
                            }
                    }
                    if tile.queue.picture {
                        if let stage { Text(stage).padding(16).allowsHitTesting(false) }
                        Sticker(state: tile.sticker).id(tile.sticker)
                    }
                }
                .frame(maxWidth: .infinity, minHeight: 144)
            }
            .clipShape(RoundedRectangle(cornerRadius: 7))
            .paper(pink ? Ink.pinkCandy : Ink.blueFrost, radius: 7)
            Text(tile.label).font(.script)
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
        .task(id: tile) {
            artwork = nil
            guard tile.state == .sent || tile.state == .rebuilt else { return }
            if let bytes = try? await load(tile.version), !Task.isCancelled { artwork = UIImage(data: bytes) }
        }
    }

    private var landscape: some View {
        Canvas { context, size in
            context.scaleBy(x: size.width / 100, y: size.height / 100)
            var hill = Path()
            hill.move(to: CGPoint(x: 0, y: 100))
            hill.addQuadCurve(to: CGPoint(x: 100, y: 54), control: CGPoint(x: 0, y: 54))
            context.stroke(hill, with: .color(Ink.inkChimney), lineWidth: 3)
            hill.addLine(to: CGPoint(x: 100, y: 100))
            context.fill(hill, with: .color(Ink.cardSnow))
            var tree = Path()
            tree.line([(44,30),(53,55),(50,55),(55,73),(51,73),(57,92),
                       (31,92),(37,73),(33,73),(38,55),(35,55)])
            context.fill(tree, with: .color(Ink.greenPine))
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
