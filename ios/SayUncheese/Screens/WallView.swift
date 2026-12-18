import SwiftUI

struct WallView: View {
    let api: APIClient
    let workshop: Workshop
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var sweeps = SweepQueue()
    @ViewState private var wall = WallState()
    @ViewState private var decided = Set<String>()
    @ViewState private var failed = false
    @ViewState private var attempt = 0
    @ViewState private var receipt: ReceiptSummary?
    @ViewState private var sending = false
    @ViewState private var sendFailed = false
    @ViewState private var receiptFailed = false
    @ViewState private var receiptRequest = 0

    var body: some View {
        ScrollView {
            VStack(spacing: 20) {
                if let receipt {
                    ReceiptView(summary: receipt, retry: withdraw).disabled(sending)
                }
                if receiptFailed {
                    Text("Could not load the receipt.")
                    Button(Words.common.retry) { receiptRequest += 1 }
                }
                if sendFailed { Text("Could not withdraw. Try again.") }
                Text(Words.wall.cards).font(.display).accessibilityAddTraits(.isHeader)
                if failed {
                    Text("Could not load cards.")
                    Button(Words.common.retry) { attempt += 1 }
                } else if wall.tiles.isEmpty {
                    Text(Words.loader.loading)
                }
                ForEach(wall.helpers, id: \.self) { helper in
                    if let facts = wall.facts[helper] {
                        VStack(spacing: 8) {
                            Text(helper).bold()
                            ForEach(facts, id: \.self) { $0.stamp }
                        }
                        .padding().frame(maxWidth: .infinity).paper(Ink.cardSnow)
                    }
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 155), spacing: 14)], spacing: 18) {
                    ForEach(wall.tiles) { tile in
                        CardTile(tile: tile, start: sweeps.starts[tile.id], api: api, workshop: workshop)
                    }
                }
            }
            .padding(18)
        }
        .onChange(of: reduced) { _, still in if still { sweeps = SweepQueue() } }
        .safeAreaInset(edge: .bottom) {
            if receipt == nil && !receiptFailed {
                Group {
                    if sending || receiptRequest > 0 || (wall.revision != nil && !sendFailed) {
                        Text(Words.loader.loading)
                    } else {
                        HoldButton(confirm: withdraw)
                    }
                }
                .padding(12).frame(maxWidth: .infinity).background(Ink.paperEggnog)
            }
        }
        .sheet(item: Binding(
            get: { wall.requests.first { !decided.contains($0.id) } },
            set: { _ in }
        )) { request in
            ApprovalSheet(request: request) { allow in
                if allow {
                    let answer = try await api.approve(request.id, in: workshop)
                    guard answer.approved else { throw URLError(.badServerResponse) }
                }
                // There is no deny route. Declining leaves this draft unapproved.
                decided.insert(request.id)
            }
            .interactiveDismissDisabled()
            .presentationDetents([.medium, .large])
        }
        .task(id: attempt) {
            failed = false
            do {
                try await EventStream(api: api, workshop: workshop).follow(after: wall.lastSeq) {
                    wall.apply($0)
                    if case .rebuilt(let item) = $0.data,
                       wall.tiles.contains(where: { $0.id == item.replaces && $0.version == item.card && $0.state == .rebuilt }) {
                        sweeps.enqueue(item.replaces, at: .now, reduced: reduced)
                    }
                    if case .released(let item) = $0.data,
                       let tile = wall.tiles.first(where: { $0.version == item.card }) {
                        sweeps.remove(tile.id)
                    }
                }
                receiptRequest += 1
            } catch {
                if !Task.isCancelled { failed = true }
            }
        }
        // An event may arrive while the POST response is still in flight.
        // Only the latest read may replace the displayed receipt.
        .task(id: receiptRequest) {
            guard receiptRequest > 0 else { return }
            receiptFailed = false
            do {
                let result = try await api.receipt(workshop)
                try Task.checkCancellation()
                guard result.takeback != nil else { throw URLError(.badServerResponse) }
                receipt = ReceiptSummary(result)
                sendFailed = false
            } catch {
                if !Task.isCancelled { receiptFailed = true }
            }
        }
    }

    private func withdraw() {
        guard !sending else { return }
        let retry = receipt?.retry == true
        sending = true
        sendFailed = false
        Task {
            defer { sending = false }
            do {
                _ = try await api.takeback(workshop)
                // A previous receipt ended the stream. Resume after that receipt.
                if retry { attempt += 1 }
                if retry || wall.receiptStatus == nil { receiptRequest += 1 }
            } catch {
                if receipt == nil || retry { sendFailed = true }
            }
        }
    }
}

private struct ApprovalSheet: View {
    let request: AccessRequest
    let choose: (Bool) async throws -> Void
    @ViewState private var busy = false
    @ViewState private var failed = false

    var body: some View {
        ScrollView {
            VStack(spacing: 20) {
                Text("Allow \(request.helper) to use your drawing for this draft?")
                    .font(.display).accessibilityAddTraits(.isHeader)
                if failed { Text("Could not approve.") }
                Button("Allow") { decide(true) }
                Button("Don't allow") { decide(false) }
            }
            .frame(maxWidth: .infinity)
            .padding(24)
            .disabled(busy)
        }
        .font(.script)
        .foregroundStyle(Ink.inkChimney)
        .background(Ink.paperEggnog)
        .buttonStyle(InkButton())
    }

    private func decide(_ allow: Bool) {
        busy = true
        Task {
            defer { busy = false }
            do { try await choose(allow) } catch { failed = true }
        }
    }
}

private struct CardTile: View {
    let tile: WallState.Tile
    let start: ContinuousClock.Instant?
    let api: APIClient
    let workshop: Workshop
    @ViewState private var artwork: UIImage?

    var body: some View {
        VStack(spacing: 12) {
            RebuildSweep(start: start) { swapped in
                if let artwork, swapped {
                    Image(uiImage: artwork).resizable().scaledToFit()
                } else {
                    Image(systemName: tile.queue.picture ? "photo" : "envelope")
                        .font(.display)
                        .frame(maxWidth: .infinity, minHeight: 86)
                        .paper(tile.queue.picture ? Ink.pinkCandy : Ink.goldTinsel)
                }
            }
            .accessibilityHidden(true)
            .overlay { Sticker(state: tile.sticker).id(tile.sticker) }
            Text(tile.queue.template).bold()
            Text(tile.queue.helper)
            switch tile.state {
            case .queued: Stamp(Words.wall.queued, "clock", Ink.paperEggnog)
            case .fetching: Stamp(Words.wall.fetching, "arrow.down", Ink.goldTinsel)
            case .made: Stamp(Words.wall.made, "paintbrush", Ink.cardSnow)
            case .sent: VerdictStamp(.sent)
            case .rebuilt: VerdictStamp(.rebuilt)
            case .notRebuilt: VerdictStamp(.notRebuilt)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity)
        .paper(Ink.cardSnow)
        .accessibilityElement(children: .combine)
        .task(id: tile.state) {
            artwork = nil
            guard tile.state == .sent || tile.state == .rebuilt else { return }
            if let bytes = try? await api.card(tile.version, in: workshop), !Task.isCancelled {
                artwork = UIImage(data: bytes)
            }
        }
    }
}

private extension HelperFact {
    @MainActor @ViewBuilder var stamp: some View {
        switch self {
        case .policy: Stamp("Policy loaded", "doc", Ink.cardSnow)
        case .cut: VerdictStamp(.cut)
        case .noneOpen: VerdictStamp(.noneOpen)
        case .notCut: VerdictStamp(.notCut)
        case .denied: VerdictStamp(.denied)
        case .notDenied: VerdictStamp(.notDenied)
        case .fetchUnchecked, .regrantUnchecked: VerdictStamp(.unchecked)
        case .refused: VerdictStamp(.refused)
        case .allowed: VerdictStamp(.allowed)
        case .noneUnsent: Stamp(Words.wall.none_unsent, "tray", Ink.blueFrost)
        }
    }
}
