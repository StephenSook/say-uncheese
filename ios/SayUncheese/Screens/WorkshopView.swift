import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.scenePhase) private var phase
    @ViewState private var loading = true
    @SceneStorage("su.intro.seen") private var seen = false
    @ViewState private var skip = false
    @ViewState private var workshop: Workshop?
    @ViewState private var photo: UIImage?
    @ViewState private var openRoom: Workshop?
    @ViewState private var receipt: ReceiptSummary?
    @ViewState private var notice: String?
    @ViewState private var expired = false
    @ViewState private var roomState: String?

    var body: some View {
        let checkIn = WorkshopCheckIn(openRoom, foreground: phase == .active, receiptVisible: receipt != nil)
        ZStack {
            if loading {
                PostmarkLoader(ready: { loading = false }, skip: { skip = true; loading = false })
            } else if expired {
                VStack(spacing: 20) {
                    PillBar(scroll: 0)
                    Text(Words.common.expired).font(.display).accessibilityAddTraits(.isHeader)
                    Button(Words.common.restart) {
                        skip = true
                        expired = false
                    }
                    Spacer()
                }
            } else if let workshop {
                WallView(api: visitAPI, workshop: workshop, photo: photo, receipt: $receipt, roomState: $roomState)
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
            await checkIn.run(api: api, expire: sessionExpired, update: { roomState = $0 })
            if !Task.isCancelled { openRoom = nil }
        }
    }

    private var visitAPI: APIClient {
        var client = api
        let id = workshop?.workshop_id
        client.onExpiry = {
            // Ignore late replies from a visit the user already left.
            if workshop?.workshop_id == id { sessionExpired() }
        }
        return client
    }

    private func sessionExpired() {
        openRoom = nil
        workshop = nil
        photo = nil
        receipt = nil
        notice = nil
        roomState = nil
        expired = true
    }

    @ViewState private var started = false

    private var drawing: some View {
        DrawView(notice: notice) { png in
            defer { if workshop == nil { openRoom = nil } }
            let room = try await visitAPI.startDrawing(png, opened: { openRoom = $0 }, notice: { notice = $0 }) {
                AccessibilityNotification.Announcement($0).post()
            }
            if !expired {
                photo = UIImage(data: png)
                workshop = room
            }
        }
    }
}
