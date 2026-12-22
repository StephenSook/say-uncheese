import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @StateObject private var owner: OwnerFlow
    @ViewState private var configuringKey = false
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

    init(api: APIClient) {
        self.api = api
        _owner = StateObject(wrappedValue: OwnerFlow(origin: api.baseURL))
    }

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
        .onChange(of: phase) { _, phase in
            if phase == .active { owner.refresh() }
        }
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
        owner.cancel()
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
        let usePhoto: (() -> Void)? = owner.available && openRoom == nil ? { owner.begin() } : nil
        let showingOwner = Binding<Bool>(get: { owner.stage != .idle }, set: { if !$0 { owner.cancel() } })
        return DrawView(notice: notice, usePhoto: usePhoto, configureKey: { configuringKey = true }) { png in
            defer { if workshop == nil { openRoom = nil } }
            let room = try await visitAPI.startDrawing(png, reusing: openRoom, opened: {
                openRoom = $0
                roomState = nil
            }, notice: { notice = $0 }) {
                AccessibilityNotification.Announcement($0).post()
            }
            if !expired {
                photo = UIImage(data: png)
                workshop = room
            }
        }
        .sheet(isPresented: $configuringKey) {
            OwnerKeyView(flow: owner)
        }
        .sheet(isPresented: showingOwner) {
            OwnerView(flow: owner, api: visitAPI, draw: {
                openRoom = owner.drawInstead()
            }, accepted: { room, data in
                openRoom = room
                photo = UIImage(data: data)
                workshop = room
            })
        }
    }
}
