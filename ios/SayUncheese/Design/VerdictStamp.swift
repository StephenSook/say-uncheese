import SwiftUI

enum Verdict: CaseIterable {
    case cut, denied, refused, notCut, notDenied, allowed, unchecked, noneOpen, sent, rebuilt, notRebuilt
    case unchanged, changed, notMade, photo
    enum Outline { case circle, square, ticket, burst }

    static func press(_ reduced: Bool) -> Double {
        reduced ? Tokens.ReducedDuration.press : Tokens.Duration.press
    }

    var wallWord: String { self == .sent ? Words.receipt.S : word }

    var word: String {
        switch self {
        case .cut: Words.stamp.cut
        case .denied: Words.stamp.denied
        case .refused: Words.stamp.refused
        case .notCut: Words.stamp.not_cut
        case .notDenied: Words.stamp.not_denied
        case .allowed: Words.stamp.allowed
        case .unchecked: Words.stamp.unchecked
        case .noneOpen: Words.stamp.none_open
        case .sent: Words.stamp.sent
        case .rebuilt: Words.stamp.rebuilt
        case .notRebuilt: Words.stamp.not_rebuilt
        case .unchanged: Words.stamp.unchanged
        case .changed: Words.stamp.changed
        case .notMade: Words.wall.not_made
        case .photo: Words.wall.photo
        }
    }

    var fill: Color {
        switch self {
        case .sent, .noneOpen, .unchanged: Ink.blueFrost
        case .unchecked, .notRebuilt, .photo: Ink.goldTinsel
        case .cut, .denied, .refused, .rebuilt: Ink.greenPine
        default: Ink.pinkCandy
        }
    }

    var shape: Outline {
        switch self {
        case .denied, .allowed, .unchecked, .unchanged: .circle
        case .refused, .sent: .ticket
        case .notCut, .rebuilt, .changed: .burst
        default: .square
        }
    }

    var outline: Path {
        var path = Path()
        switch shape {
        case .circle: path.addEllipse(in: CGRect(x: 2, y: 2, width: 28, height: 28))
        case .square: path.line([(3,3),(29,2),(30,29),(2,30)])
        case .ticket:
            path.line([(2,5),(30,5),(30,12)])
            path.addQuadCurve(to: CGPoint(x: 30, y: 20), control: CGPoint(x: 23, y: 16))
            path.addLine(to: CGPoint(x: 30, y: 27))
            path.addLine(to: CGPoint(x: 2, y: 27))
            path.addLine(to: CGPoint(x: 2, y: 20))
            path.addQuadCurve(to: CGPoint(x: 2, y: 12), control: CGPoint(x: 9, y: 16))
        case .burst:
            path.line([(16,1),(20,6),(27,5),(26,12),(31,16),(26,20),(27,27),(20,26),
                       (16,31),(12,26),(5,27),(6,20),(1,16),(6,12),(5,5),(12,6)])
        }
        path.closeSubpath()
        return path
    }

    var icon: Path {
        var p = Path()
        switch self {
        case .cut: p.line([(9,9),(23,23)]); p.line([(9,23),(23,9)])
        case .denied: p.line([(8,16),(24,16)])
        case .refused: p.line([(22,20),(22,14),(11,14)]); p.line([(15,10),(11,14),(15,18)])
        case .notCut: p.line([(16,10),(16,17)]); p.line([(16,22),(16,21)])
        case .notDenied: p.line([(8,16),(24,16)]); p.line([(18,10),(24,16),(18,22)])
        case .allowed:
            p.line([(10,15),(10,24),(22,24),(22,15),(10,15)])
            p.line([(13,15),(13,11)])
            p.addArc(center: CGPoint(x: 17, y: 11), radius: 4,
                     startAngle: .degrees(180), endAngle: .degrees(360), clockwise: false)
        case .unchecked:
            p.addArc(center: CGPoint(x: 16, y: 12), radius: 4,
                     startAngle: .degrees(-180), endAngle: .degrees(55), clockwise: false)
            p.addLine(to: CGPoint(x: 16, y: 17))
            p.addLine(to: CGPoint(x: 16, y: 18))
            p.line([(16,23),(16,22)])
        case .noneOpen:
            p.line([(8,16),(13,16),(15,19),(18,19),(20,16),(24,16)])
            p.line([(8,16),(8,23),(24,23),(24,16),(21,9),(11,9),(8,16)])
        case .sent: p.line([(9,11),(23,11),(23,21),(9,21),(9,11)]); p.line([(9,11),(16,17),(23,11)])
        case .rebuilt: p.line([(9,16),(14,21),(23,11)])
        case .notRebuilt: p.line([(12,10),(12,22)]); p.line([(20,10),(20,22)])
        case .photo:
            p.line([(7,8),(25,8),(25,24),(7,24),(7,8)])
            p.line([(8,21),(14,15),(18,19),(21,16),(25,20)])
            p.line([(20,12),(21,12)])
        case .notMade: p.line([(9,16),(23,16)])
        case .unchanged, .changed:
            p.line([(9,13),(23,13)])
            p.line([(9,19),(23,19)])
            if self == .changed { p.line([(20,9),(12,23)]) }
        }
        return p
    }
}

extension Path {
    mutating func line(_ pairs: [(CGFloat, CGFloat)]) {
        addLines(pairs.map { CGPoint(x: $0.0, y: $0.1) })
    }
}

struct VerdictStamp: View {
    let kind: Verdict
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var landed = false

    private let label: String

    init(_ kind: Verdict, onWall: Bool = false) {
        self.kind = kind
        label = onWall ? kind.wallWord : kind.word
    }

    var body: some View {
        let edge = kind.shape == .circle
            ? UnevenRoundedRectangle(cornerRadii: .init(topLeading: 32, bottomLeading: 32,
                                                        bottomTrailing: 32, topTrailing: 32))
            : UnevenRoundedRectangle(topLeadingRadius: 9, bottomLeadingRadius: 6,
                                     bottomTrailingRadius: 10, topTrailingRadius: 6)
        HStack(spacing: 6) {
            ZStack {
                kind.outline.fill(Ink.paperEggnog)
                kind.outline.stroke(style: StrokeStyle(lineWidth: 2.5, lineJoin: .round))
                kind.icon.stroke(style: StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round))
            }.frame(width: 32, height: 32)
            Text(label).font(.custom("ProtestRiot-Regular", size: 17, relativeTo: .body))
        }
        .foregroundStyle(Ink.inkChimney)
        .padding(.vertical, 6).padding(.leading, 7).padding(.trailing, 11)
        .background(kind.fill, in: edge)
        .overlay(edge.strokeBorder(Ink.inkChimney, lineWidth: 3))
        .rotationEffect(.degrees(-2))
        .scaleEffect(landed || reduced ? 1 : 1.15)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .onAppear {
            withAnimation(reduced ? nil : Tokens.TimingCurve.easeSnap(Verdict.press(reduced))) {
                landed = true
            }
        }
    }
}
