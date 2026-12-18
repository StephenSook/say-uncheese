import SwiftUI

// Select SwiftUI's property wrapper without requiring the State macro plugin.
typealias ViewState<Value> = SwiftUI.State<Value>
typealias Ink = Tokens.Palette

extension Font {
    static let display = Font.custom("ProtestRiot-Regular", size: 40, relativeTo: .largeTitle)
    static let script = Font.custom("ShantellSans-Light", size: 18, relativeTo: .body).weight(.medium)
}

extension View {
    func paper(_ color: Color, radius: CGFloat = 16) -> some View {
        let edge = RoundedRectangle(cornerRadius: radius)
        return background(color, in: edge)
            .overlay(edge.strokeBorder(Ink.inkChimney, lineWidth: 3).allowsHitTesting(false))
    }
}

struct InkButton: ButtonStyle {
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        let dark = enabled && !configuration.isPressed
        configuration.label
            .font(.script)
            .multilineTextAlignment(.center)
            .padding(.horizontal, 18).padding(.vertical, 10)
            .frame(minWidth: 44, minHeight: 44)
            .foregroundStyle(dark ? Ink.paperEggnog : Ink.inkChimney)
            .paper(dark ? Ink.inkChimney : enabled ? Ink.goldTinsel : Ink.paperEggnog)
            .contentShape(Rectangle())
    }
}

struct Stamp: View {
    let word: String
    let icon: String
    let fill: Color

    init(_ word: String, _ icon: String, _ fill: Color) {
        self.word = word
        self.icon = icon
        self.fill = fill
    }

    var body: some View {
        Label(word, systemImage: icon)
            .font(.script.bold())
            .foregroundStyle(Ink.inkChimney)
            .padding(.horizontal, 12).padding(.vertical, 8)
            .paper(fill, radius: 9)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(word)
    }
}
