import SwiftUI

@main
struct SayUncheeseApp: App {
    private var baseURL: URL? {
        guard let raw = Bundle.main.object(forInfoDictionaryKey: "API_BASE_URL") as? String,
              let url = URL(string: raw), url.scheme == "https", url.host != nil else { return nil }
        return url
    }

    var body: some Scene {
        WindowGroup {
            NavigationStack {
                ZStack {
                    Tokens.Palette.paperEggnog.ignoresSafeArea()
                    if let baseURL {
                        WorkshopView(api: APIClient(baseURL: baseURL))
                    } else {
                        PillScroll(title: Words.native.apiMissing) { EmptyView() }
                    }
                }
                .font(.script)
                .foregroundStyle(Ink.inkChimney)
                .buttonStyle(SnowButton())
                .tint(Ink.inkChimney)
            }
        }
    }
}
