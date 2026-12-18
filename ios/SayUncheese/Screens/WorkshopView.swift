import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var loading = true
    @SceneStorage("su.intro.seen") private var seen = false
    @ViewState private var skip = false
    @ViewState private var workshop: Workshop?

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
        DrawView { png in
            let session = try await api.create()
            _ = try await api.picture(png, in: session)
            try await api.grant(session)
            workshop = session
        }
    }
}
