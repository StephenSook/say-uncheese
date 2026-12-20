import SwiftUI

struct WallView: View {
    let api: APIClient
    let workshop: Workshop
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var opened: OpenedCard?
    @ViewState private var sweeps = SweepQueue()
    @ViewState private var wall = WallState()
    @ViewState private var decided = Set<String>()
    @ViewState private var failure: EventStream.Failure?
    @ViewState private var action = EventStream.Action.follow
    @ViewState private var attempt = 0
    @Binding var receipt: ReceiptSummary?
    let startFailed: Bool
    let expire: () -> Void
    @ViewState private var sending = false
    private var busy: Bool { sending || failure == .checking }

    var body: some View {
        PillScroll(title: Words.wall.cards) {
            VStack(spacing: 20) {
                if let receipt, !busy {
                    ReceiptView(summary: receipt, retry: { retry(.receipt) })
                }
                switch failure {
                case .receipt, .broken:
                    if failure == .broken {
                        Text(Words.wall.broken)
                    } else {
                        Text(Words.native.receiptFailed)
                    }
                    Button(Words.common.retry) { retry(.recover) }.disabled(sending)
                case .takeback:
                    Text(Words.native.sendFailed)
                case .checking, .stuck, .expired:
                    EmptyView()
                case nil:
                    if wall.tiles.isEmpty && receipt == nil {
                        Text(startFailed ? Words.receipt.incomplete : Words.loader.loading)
                    }
                }
                // Keep the hold reachable while a helper waits for an answer.
                if receipt == nil {
                    ForEach(wall.requests.filter { !decided.contains($0.id) }) { request in
                        ApprovalPrompt(request: request) { allow in
                            if allow {
                                let answer = try await api.approve(request.id, in: workshop)
                                guard answer.approved else { throw URLError(.badServerResponse) }
                            }
                            // There is no deny route. Declining leaves this draft unapproved.
                            decided.insert(request.id)
                        }
                        .disabled(sending)
                    }
                }
                CardWall(wall: wall, sweeps: sweeps, retry: { retry(.card) }, open: { opened = $0 }) { id in
                    try await api.card(id, in: workshop)
                }
                .disabled(busy)
            }
            .padding(18)
        }
        .onAppear { announceVerdicts() }
        .onDisappear { workshop.announcements.leave() }
        .onReceive(NotificationCenter.default.publisher(for: UIAccessibility.announcementDidFinishNotification)) { note in
            guard let info = note.userInfo,
                  let message = info[UIAccessibility.announcementStringValueUserInfoKey] as? String,
                  let success = info[UIAccessibility.announcementWasSuccessfulUserInfoKey] as? Bool else { return }
            workshop.announcements.finish(message, success: success)
            announceVerdicts()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIAccessibility.voiceOverStatusDidChangeNotification)) { _ in
            if UIAccessibility.isVoiceOverRunning { announceVerdicts() }
            else { workshop.announcements.leave() }
        }
        .onChange(of: reduced) { _, still in if still { sweeps = SweepQueue() } }
        .safeAreaInset(edge: .bottom) {
            if (receipt == nil || busy) && failure != .receipt && failure != .broken {
                Group {
                    if failure == .stuck {
                        VStack {
                            Text(Words.receipt.incomplete)
                            Button(Words.common.retry) { retry(.receipt) }
                        }
                    } else if busy || wall.revision != nil {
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
        .task(id: failure == .checking) {
            guard failure == .checking else { return }
            do {
                let room = try await EventStream(api: api, workshop: workshop).settle()
                guard !Task.isCancelled, failure == .checking else { return }
                if room.state == "done" {
                    show(room)
                } else if receipt == nil {
                    failure = .stuck
                    return
                } else {
                    // No event displaced the previous receipt.
                    failure = nil
                }
                attempt += 1
            } catch EventStream.Failure.expired {
                if !Task.isCancelled { expire() }
            } catch {}
        }
        .task(id: attempt) {
            let request = action
            // Reappearing must never repeat a POST.
            action = .follow
            if request == .follow && receipt != nil && failure != .checking { return }
            defer { if request != .follow { sending = false } }
            do {
                let stream = EventStream(api: api, workshop: workshop)
                let result = try await stream.load(request, after: wall.lastSeq) {
                    receipt = nil
                    wall.apply($0)
                    if case .receipt = $0.data { failure = nil }
                    announceVerdicts()
                    if case .rebuilt(let item) = $0.data,
                       wall.tiles.contains(where: { $0.id == item.replaces && $0.version == item.card && $0.state == .rebuilt }) {
                        sweeps.enqueue(item.replaces, at: .now, reduced: reduced)
                    }
                    if case .released(let item) = $0.data,
                       let tile = wall.tiles.first(where: { $0.version == item.card }) {
                        sweeps.remove(tile.id)
                    }
                }
                try Task.checkCancellation()
                show(result)
            } catch let issue as EventStream.Failure {
                guard !Task.isCancelled else { return }
                if issue == .expired { expire() }
                else if issue == .takeback {
                    failure = wall.revision == nil ? .takeback : .checking
                    attempt += 1
                } else if failure != .checking && failure != .stuck { failure = issue }
            } catch {
                if !Task.isCancelled { failure = .broken }
            }
        }
    }

    private func show(_ result: Receipt) {
        failure = nil
        receipt = ReceiptSummary(result)
        wall.reconcile(result)
        announceVerdicts()
    }

    private func retry(_ source: EventStream.Action) {
        guard !busy else { return }
        failure = nil
        sending = true
        action = source
        attempt += 1
    }

    private func announceVerdicts() {
        guard UIAccessibility.isVoiceOverRunning else { return }
        workshop.announcements.publish(wall) { message in
            var announcement = AttributedString(message)
            announcement.accessibilitySpeechAnnouncementPriority = .low
            AccessibilityNotification.Announcement(announcement).post()
        }
    }

    private func withdraw() {
        guard !sending else { return }
        if failure == .takeback {
            retry(.hold)
            return
        }
        sending = true
        Task {
            defer { sending = false }
            do {
                _ = try await api.takeback(workshop)
            } catch {
                guard receipt == nil, wall.receiptStatus == nil else { return }
                let issue = EventStream.Failure.classify(error, fallback: .takeback)
                if issue == .expired { expire() }
                else { failure = wall.revision == nil ? .takeback : .checking }
            }
        }
    }
}

private struct ApprovalPrompt: View {
    let request: AccessRequest
    let choose: (Bool) async throws -> Void
    @ViewState private var busy = false
    @ViewState private var failed = false

    var body: some View {
        VStack(spacing: 12) {
            Text(Words.native.approval(request.helper)).accessibilityAddTraits(.isHeader)
            if failed { Text(Words.native.approvalFailed) }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 12) { buttons }
                VStack(spacing: 12) { buttons }
            }
        }
        .multilineTextAlignment(.center)
        .fixedSize(horizontal: false, vertical: true)
        .frame(maxWidth: .infinity)
        .padding(16)
        .paper(Ink.cardSnow)
        .accessibilityElement(children: .contain)
        .disabled(busy)
    }

    @ViewBuilder private var buttons: some View {
        choice(Words.native.allow, Ink.goldTinsel, true)
        choice(Words.native.decline, Ink.cardSnow, false)
    }

    private func choice(_ label: String, _ fill: Color, _ allow: Bool) -> some View {
        Button { decide(allow) } label: {
            Text(label)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 16).padding(.vertical, 10)
                .frame(minWidth: 44, minHeight: 44)
                .paper(fill, radius: 12)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func decide(_ allow: Bool) {
        busy = true
        Task {
            defer { busy = false }
            do { try await choose(allow) } catch { failed = true }
        }
    }
}
