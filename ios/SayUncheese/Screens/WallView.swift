import SwiftUI

struct WallView: View {
    let api: APIClient
    let workshop: Workshop
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var opened: OpenedCard?
    @ViewState private var live = WallAnnouncements()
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
                CardWall(wall: wall, sweeps: sweeps, retry: withdraw, open: { opened = $0 }) { id in
                    try await api.card(id, in: workshop)
                }
                .disabled(sending)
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
        .coordinateSpace(name: "wall")
        .allowsHitTesting(opened == nil)
        .accessibilityHidden(opened != nil)
        .overlay {
            if let opened { CardDetail(card: opened) { self.opened = nil } }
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
                    for message in live.consume(wall) {
                        var announcement = AttributedString(message)
                        announcement.accessibilitySpeechAnnouncementPriority = .low
                        AccessibilityNotification.Announcement(announcement).post()
                    }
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
        let retry = receipt?.retry == true || wall.needsRetry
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
