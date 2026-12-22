import SwiftUI

struct WallView: View {
    private enum Grant { case start, sent, retry }
    @ViewState private var grant = Grant.start
    let api: APIClient
    let workshop: Workshop
    let photo: UIImage?
    @Environment(\.accessibilityReduceMotion) private var reduced
    @StateObject private var pictures = WallPicture()
    @ViewState private var opened: OpenedCard?
    @ViewState private var showingReceipt = false
    @ViewState private var sweeps = SweepQueue()
    @ViewState private var wall = WallState()
    @ViewState private var decided = Set<String>()
    @ViewState private var action = EventStream.Action.follow
    @ViewState private var attempt = 0
    @Binding var receipt: ReceiptSummary?
    @Binding var roomState: String?

    private var startFailed: Bool { roomState == "failed" }
    private var started: Bool {
        grant == .sent || wall.lastSeq > 0 && wall.hasVisitEvent
            || roomState == "granting" || roomState == "ready" || startFailed
    }

    var body: some View {
        PillScroll(title: Words.wall.cards) {
            VStack(spacing: 20) {
                if grant == .retry && !started {
                    Text(Words.common.offline)
                    Button(Words.draw.make) {
                        if wall.failure == .broken {
                            wall.failure = nil
                            attempt += 1
                        }
                        grant = .start
                    }
                    .buttonStyle(SnowButton(fill: Ink.redHolly))
                } else {
                    status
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
                        .disabled(wall.sending)
                    }
                }
                CardWall(wall: wall, sweeps: sweeps, photo: photo, pictures: pictures,
                         retry: { retry(.card) }, open: { opened = $0 }) { id in
                    try await api.card(id, in: workshop)
                }
                .disabled(wall.busy)
            }
            .padding(.horizontal, 20).padding(.bottom, 32)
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
            if receipt != nil && !wall.busy {
                Button(Words.receipt.open) { showingReceipt = true }
                    .buttonStyle(SnowButton(fill: Ink.blueFrost))
                    .wallFooter()
            } else if started, wall.failure != .receipt && wall.failure != .broken {
                Group {
                    if wall.failure == .stuck {
                        VStack {
                            Text(Words.receipt.incomplete)
                            Button(Words.common.retry) { retry(.receipt) }
                        }
                    } else if wall.busy || wall.revision != nil {
                        Text(Words.loader.loading)
                    } else {
                        HoldButton(confirm: withdraw)
                    }
                }
                .wallFooter()
            }
        }
        .coordinateSpace(name: "wall")
        .allowsHitTesting(opened == nil && !showingReceipt)
        .accessibilityHidden(opened != nil || showingReceipt)
        .overlay {
            if let opened {
                CardDetail(card: opened) { self.opened = nil }
            } else if showingReceipt, let receipt {
                ReceiptView(summary: receipt, checks: wall.checks, retry: {
                    showingReceipt = false
                    retry(.receipt)
                }, close: { showingReceipt = false }, tiles: wall.tiles,
                            pictures: pictures.images, open: { opened = $0 })
            }
        }
        .onChange(of: showingReceipt) { _, _ in
            UIAccessibility.post(notification: .screenChanged, argument: nil)
        }
        .onChange(of: receipt == nil) { _, missing in
            if missing { showingReceipt = false }
        }
        // Keep the hold and the stream live even if the grant reply never arrives.
        .task(id: grant) {
            guard !started else { return }
            if grant == .retry {
                if let room = try? await api.receipt(workshop), !Task.isCancelled { roomState = room.state }
                return
            }
            do {
                try await api.grant(workshop)
                grant = .sent
            } catch {
                if !Task.isCancelled { grant = .retry }
            }
        }
        .task(id: wall.checking) {
            guard wall.checking else { return }
            do {
                let room = try await EventStream(api: api, workshop: workshop).settle()
                guard !Task.isCancelled, wall.checking else { return }
                if room.state == "done" {
                    show(room)
                } else {
                    wall.checking = false
                    wall.sending = false
                    wall.failure = .stuck
                }
                // Keep following. The last facts can arrive after the receipt read.
            } catch {}
        }
        .task(id: attempt) {
            let owner = attempt
            let request = action
            // Reappearing must never repeat a POST.
            action = .follow
            if request == .follow && receipt != nil && wall.failure != .takeback { return }
            defer { if request != .follow && owner == attempt { wall.sending = false } }
            do {
                let stream = EventStream(api: api, workshop: workshop)
                let result = try await stream.load(request, after: wall.lastSeq,
                                                   receiptSeen: wall.receiptStatus != nil, onResume: {
                    if owner == attempt { wall.sending = false }
                }, onLostReply: {
                    if owner == attempt && receipt != nil && !wall.complete {
                        wall.failure = .takeback
                        wall.sending = false
                    }
                }) {
                    guard owner == attempt else { return }
                    if !wall.complete { receipt = nil }
                    wall.apply($0)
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
                if owner == attempt { show(result) }
            } catch let issue as EventStream.Failure {
                guard owner == attempt, !Task.isCancelled, issue != .expired, !wall.complete || receipt == nil else { return }
                if issue == .takeback || issue == .stuck {
                    wall.sending = false
                    wall.failure = receipt == nil ? issue : .takeback
                    attempt += 1
                } else if !wall.checking && wall.failure != .stuck {
                    wall.sending = false
                    wall.failure = issue
                }
            } catch {
                if owner == attempt && !Task.isCancelled { wall.failure = .broken }
            }
        }
    }

    @ViewBuilder private var status: some View {
        switch wall.failure {
        case .receipt, .broken:
            if wall.failure == .broken {
                Text(Words.wall.broken)
            } else {
                Text(Words.native.receiptFailed)
            }
            Button(Words.common.retry) { retry(.recover) }.disabled(wall.sending)
        case .takeback:
            if !wall.checking { Text(Words.native.sendFailed) }
        case .stuck, .expired:
            EmptyView()
        case nil:
            if (wall.tiles.isEmpty || startFailed) && receipt == nil {
                Text(startFailed ? Words.receipt.incomplete : Words.loader.loading)
            }
        }
    }

    private func show(_ result: Receipt) {
        wall.failure = nil
        receipt = ReceiptSummary(result)
        wall.reconcile(result)
        announceVerdicts()
    }

    private func retry(_ source: EventStream.Action) {
        guard wall.beginRequest() else { return }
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
        guard wall.revision == nil, receipt == nil else { return }
        if wall.failure == .takeback {
            retry(.hold)
            return
        }
        guard wall.beginRequest() else { return }
        let owner = attempt
        Task {
            do {
                _ = try await api.takeback(workshop)
            } catch {
                guard owner == attempt, wall.sending else { return }
                wall.sending = false
                if EventStream.Failure.classify(error, fallback: .takeback) != .expired {
                    wall.failure = .takeback
                }
            }
        }
    }
}

extension View {
    func wallFooter() -> some View {
        padding(14).frame(maxWidth: .infinity).background(Ink.paperEggnog)
            .overlay(alignment: .top) {
                Line().stroke(Ink.inkChimney, style: .init(lineWidth: 3, dash: [6])).frame(height: 1)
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
            Text(Words.native.approval(request.helper)).bold()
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
        }
        .buttonStyle(SnowButton(fill: fill))
        .frame(minWidth: 44, minHeight: 44)
    }

    private func decide(_ allow: Bool) {
        busy = true
        Task {
            defer { busy = false }
            do { try await choose(allow) } catch { failed = true }
        }
    }
}
