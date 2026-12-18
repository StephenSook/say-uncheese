import SwiftUI

extension Font {
    static let display = Font.custom("ProtestRiot-Regular", size: 40, relativeTo: .largeTitle)
    static let script = Font.custom("ShantellSans-Light", size: 18, relativeTo: .body).weight(.medium)
}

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
                    if baseURL != nil {
                        Text("Say Uncheese").font(.display)
                    } else {
                        Text("API address missing.")
                    }
                }
                .font(.script)
                .foregroundStyle(Tokens.Palette.inkChimney)
            }
        }
    }
}
