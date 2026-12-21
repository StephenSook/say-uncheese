import SwiftUI

// Widen slow strokes and taper by distance along the line, independent of display scale.
enum Freehand {
    static func outline(_ points: [CGPoint], size: CGFloat, thinning: CGFloat, taper: CGFloat) -> Path {
        var path = Path()
        guard let first = points.first else { return path }
        var distances = [CGFloat.zero]
        for (a, b) in zip(points, points.dropFirst()) {
            distances.append((distances.last ?? 0) + hypot(b.x - a.x, b.y - a.y))
        }
        let length = distances.last ?? 0
        var previous = first
        var radius = size / 2
        for (i, p) in points.enumerated() {
            let dx = p.x - previous.x, dy = p.y - previous.y
            let speed = hypot(dx, dy)
            let edge = min(distances[i], length - distances[i])
            let scale = taper > 0 && length > 0 ? min(1, edge / min(taper, length / 2)) : 1
            let width = size / 2 * (1 + thinning * (1 - min(2, speed / size)))
            let r = max(0.1, width * scale)
            if speed > 0 {
                let nx = -dy / speed, ny = dx / speed
                path.line([(previous.x + nx * radius, previous.y + ny * radius),
                           (p.x + nx * r, p.y + ny * r), (p.x - nx * r, p.y - ny * r),
                           (previous.x - nx * radius, previous.y - ny * radius)])
                path.closeSubpath()
            }
            path.addEllipse(in: CGRect(x: p.x - r, y: p.y - r, width: r * 2, height: r * 2))
            previous = p
            radius = r
        }
        return path
    }
}

struct BoilMark: View {
    enum Kind {
        case snowflake, star, swash, arrow

        var lines: [[(CGFloat, CGFloat)]] {
            switch self {
            case .snowflake:
                [[(32,3),(32,61)],[(6,17),(58,47)],[(6,47),(58,17)],
                 [(23,9),(32,20),(41,9)],[(23,55),(32,44),(41,55)],
                 [(6,28),(20,25),(16,12)],[(48,52),(44,39),(58,36)],
                 [(6,36),(20,39),(16,52)],[(48,12),(44,25),(58,28)]]
            case .star:
                [[(31,3),(34,23)],[(39,26),(54,9)],[(44,32),(61,35)],[(39,39),(49,56)],
                 [(31,43),(28,61)],[(24,39),(8,51)],[(3,29),(21,31)],[(13,7),(26,24)]]
            case .swash: [[(2,40),(10,34),(29,29),(48,28),(62,31),(36,34),(17,41)]]
            case .arrow: [[(4,48),(9,31),(21,20),(38,18),(57,32)],[(48,12),(60,34),(36,38)]]
            }
        }
    }

    let kind: Kind
    var seed: UInt32 = 1
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var drawn = false
    @ViewState private var start = Date.now

    nonisolated static func frame(elapsed: Double, reduced: Bool) -> Int {
        reduced ? 0 : Int(max(0, elapsed) / Tokens.Duration.marksBoil) % 3
    }

    nonisolated static func trace(_ reduced: Bool) -> Double {
        reduced ? Tokens.ReducedDuration.drawIn : Tokens.Duration.drawIn
    }

    private func variants() -> [Path] {
        var state = seed
        func jitter() -> CGFloat {
            state = state &* 1664525 &+ 1013904223
            return CGFloat(state) / 0x80000000 - 1
        }
        return (0..<3).map { _ in
            var frame = Path()
            for line in kind.lines {
                let points = line.map { CGPoint(x: $0.0 + jitter(), y: $0.1 + jitter()) }
                frame.addPath(Freehand.outline(points, size: 4, thinning: 0.25, taper: 0))
            }
            return frame
        }
    }

    var body: some View {
        let paths = variants()
        GeometryReader { box in
            let scale = CGAffineTransform(scaleX: box.size.width / 64, y: box.size.height / 64)
            TimelineView(.animation(minimumInterval: Tokens.Duration.marksBoil, paused: reduced)) { frame in
                let i = Self.frame(elapsed: frame.date.timeIntervalSince(start), reduced: reduced)
                paths[i].applying(scale).fill(Ink.inkChimney)
            }
            .mask {
                ForEach(kind.lines.indices, id: \.self) { index in
                    Path { $0.line(kind.lines[index]) }.applying(scale)
                        .trim(from: 0, to: reduced || drawn ? 1 : 0)
                        .stroke(style: .init(lineWidth: 14 * scale.a, lineCap: .round, lineJoin: .round))
                }
            }
        }
        .aspectRatio(1, contentMode: .fit)
        .allowsHitTesting(false).accessibilityHidden(true)
        .onAppear {
            start = .now
            withAnimation(reduced ? nil : Tokens.TimingCurve.easeSnap(Self.trace(reduced))) { drawn = true }
        }
    }
}
