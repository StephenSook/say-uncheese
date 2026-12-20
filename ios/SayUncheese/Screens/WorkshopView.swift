import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.scenePhase) private var phase
    @ViewState private var loading = true
    @SceneStorage("su.intro.seen") private var seen = false
    @ViewState private var skip = false
    @ViewState private var workshop: Workshop?
    @ViewState private var openRoom: Workshop?
    @ViewState private var receipt: ReceiptSummary?
    @ViewState private var notice: String?
    @ViewState private var expired = false
    @ViewState private var startFailed = false

    var body: some View {
        let checkIn = WorkshopCheckIn(openRoom, foreground: phase == .active, receiptVisible: receipt != nil)
        ZStack {
            if loading {
                PostmarkLoader(ready: { loading = false }, skip: { skip = true; loading = false })
            } else if expired {
                Text(Words.common.expired)
            } else if let workshop {
                WallView(api: api, workshop: workshop, receipt: $receipt,
                         startFailed: startFailed, expire: sessionExpired)
            } else {
                WindowDive(target: skip || seen && !started ? .zero : nil) {
                    IntroView()
                } main: {
                    drawing
                }
                .onAppear {
                    if !seen && !skip && !reduced { started = true; seen = true }
                }
            }
        }
        .transaction { if reduced { $0.disablesAnimations = true } }
        .task(id: checkIn.id) {
            guard checkIn.id != nil else { return }
            await checkIn.run(api: api, expire: sessionExpired, startFailed: { startFailed = $0 })
            if !Task.isCancelled { openRoom = nil }
        }
    }

    private func sessionExpired() {
        openRoom = nil
        expired = true
    }

    @ViewState private var started = false

    private var drawing: some View {
        DrawView(notice: notice) { png in
            defer { if workshop == nil { openRoom = nil } }
            workshop = try await api.startDrawing(png, opened: { openRoom = $0 }, notice: { notice = $0 }) {
                AccessibilityNotification.Announcement($0).post()
            }
        }
    }
}
