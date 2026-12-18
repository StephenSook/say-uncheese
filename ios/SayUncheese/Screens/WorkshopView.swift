import SwiftUI

struct WorkshopView: View {
    let api: APIClient
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var loading = true
    @ViewState private var intro = true
    @ViewState private var workshop: Workshop?

    var body: some View {
        Group {
            if loading {
                PostmarkLoader(ready: { loading = false }, skip: { intro = false; loading = false })
            } else if intro && !reduced {
                IntroView { intro = false }
            } else if let workshop {
                WallView(api: api, workshop: workshop)
            } else {
                DrawView { png in
                    let session = try await api.create()
                    _ = try await api.picture(png, in: session)
                    try await api.grant(session)
                    workshop = session
                }
                .onAppear { intro = false }
            }
        }
        .transaction { if reduced { $0.disablesAnimations = true } }
    }
}
