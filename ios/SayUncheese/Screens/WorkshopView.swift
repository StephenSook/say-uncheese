import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var loading = true
    @SceneStorage("su.intro.seen") private var seen = false
    @ViewState private var skip = false
    @ViewState private var workshop: Workshop?
    @ViewState private var notice: String?

    var body: some View {
        Group {
            if loading {
                PostmarkLoader(ready: { loading = false }, skip: { skip = true; loading = false })
            } else if let workshop {
                WallView(api: api, workshop: workshop)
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
    }

    @ViewState private var started = false

    private var drawing: some View {
        DrawView(notice: notice) { png in
            workshop = try await api.startDrawing(png, notice: { notice = $0 }) {
                AccessibilityNotification.Announcement($0).post()
            }
        }
    }
}
