import SwiftUI

struct PlainArt: View {
    let item: PlainItem

    var body: some View {
        Canvas { context, size in
            let scale = min(size.width, size.height) / 100
            context.translateBy(x: (size.width - 100 * scale) / 2, y: (size.height - 100 * scale) / 2)
            context.scaleBy(x: scale, y: scale)
            var paper = Path(), lines = Path()
            let seal: Path
            switch item {
            case .envelope:
                paper.addRoundedRect(in: CGRect(x: 12, y: 24, width: 76, height: 54),
                                     cornerSize: CGSize(width: 5, height: 5))
                lines.line([(14,27),(50,56),(86,27)])
                lines.line([(14,75),(39,48)])
                lines.line([(86,75),(61,48)])
                seal = Path(ellipseIn: CGRect(x: 41, y: 46, width: 18, height: 18))
            case .tag:
                paper.line([(34,12),(66,12),(80,31),(80,88),(20,88),(20,31)])
                paper.closeSubpath()
                seal = Path(ellipseIn: CGRect(x: 44, y: 23, width: 12, height: 12))
                lines.move(to: CGPoint(x: 50, y: 29))
                lines.addQuadCurve(to: CGPoint(x: 74, y: 6), control: CGPoint(x: 58, y: 12))
                lines.line([(34,54),(66,54)])
                lines.line([(34,68),(58,68)])
            }
            context.fill(paper, with: .color(Ink.cardSnow))
            context.fill(seal, with: .color(item == .envelope ? Ink.redHolly : Ink.goldTinsel))
            for path in [paper, lines, seal] {
                context.stroke(path, with: .color(Ink.inkChimney),
                               style: StrokeStyle(lineWidth: 3, lineCap: .round, lineJoin: .round))
            }
        }
        .accessibilityHidden(true)
    }
}
