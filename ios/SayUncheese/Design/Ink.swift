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
