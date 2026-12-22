import SwiftUI
import UIKit

struct Drawing {
    // Store points in a unit square so rotation and export use the same strokes.
    var strokes = [[CGPoint]]()

    static let doodle: Drawing = {
        func arc(_ radius: CGFloat, _ end: CGFloat) -> [CGPoint] {
            (0...64).map { index in
                let angle = CGFloat(index) / 64 * end
                return CGPoint(x: 0.5 + radius * cos(angle), y: 0.5 + radius * sin(angle))
            }
        }
        return Drawing(strokes: [
            arc(0.39, 2 * .pi), arc(0.19, .pi),
            [CGPoint(x: 0.36, y: 0.38), CGPoint(x: 0.36, y: 0.44)],
            [CGPoint(x: 0.64, y: 0.38), CGPoint(x: 0.64, y: 0.44)]
        ])
    }()

    var position = CGPoint(x: 256, y: 256)

    mutating func move(dx: CGFloat, dy: CGFloat, draw: Bool) {
        let from = position
        position.x = min(512, max(0, from.x + dx * 8))
        position.y = min(512, max(0, from.y + dy * 8))
        if draw {
            strokes.append([from, position].map { CGPoint(x: $0.x / 512, y: $0.y / 512) })
        }
    }

    var hint: String {
        Words.native.position(Int(position.x), Int(position.y))
    }

    func path(side: CGFloat) -> Path {
        var path = Path()
        for stroke in strokes {
            let points = stroke.map { CGPoint(x: $0.x * 512, y: $0.y * 512) }
            path.addPath(Freehand.outline(points, size: 7, thinning: 0.35, taper: points.count > 2 ? 12 : 0))
        }
        return path.applying(.init(scaleX: side / 512, y: side / 512))
    }

    @MainActor
    func png() -> Data? {
        let side: CGFloat = 512
        let size = CGSize(width: side, height: side)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        format.opaque = true
        format.preferredRange = .standard
        let data = UIGraphicsImageRenderer(size: size, format: format).pngData { renderer in
            UIColor(Ink.cardSnow).setFill()
            renderer.fill(CGRect(origin: .zero, size: size))
            let context = renderer.cgContext
            context.setFillColor(UIColor(Ink.inkChimney).cgColor)
            context.addPath(path(side: side).cgPath)
            context.fillPath()
        }

        // Keep whole PNG chunks, including their checksums. The API rejects metadata.
        var clean = Data(data.prefix(8))
        var index = 8
        while index + 12 <= data.count {
            let length = data[index..<index+4].reduce(0) { ($0 << 8) | Int($1) }
            let end = index + 12 + length
            guard end <= data.count else { return nil }
            let kind = String(decoding: data[index+4..<index+8], as: UTF8.self)
            if ["IHDR", "PLTE", "tRNS", "IDAT", "IEND"].contains(kind) {
                clean.append(data[index..<end])
            }
            if kind == "IEND" { return clean }
            index = end
        }
        return nil
    }
}

struct DrawView: View {
    var notice: String? = nil
    var usePhoto: (() -> Void)? = nil
    var configureKey: (() -> Void)? = nil
    let submit: @MainActor (Data) async throws -> Void
    @ViewState private var drawing = Drawing()
    @ViewState private var active = false
    @ViewState private var busy = false
    @ViewState private var failed = false

    var body: some View {
        PillScroll(title: Words.draw.label) {
            VStack(spacing: 20) {
                GeometryReader { frame in
                    let side = frame.size.width
                    Canvas { context, _ in
                        context.fill(drawing.path(side: side), with: .color(Ink.inkChimney))
                    }
                    .clipped()
                    .paper(Ink.cardSnow, radius: 9)
                    .contentShape(Rectangle())
                    .gesture(DragGesture(minimumDistance: 0)
                        .onChanged { drag in
                            guard side > 0, !busy else { return }
                            if !active {
                                drawing.strokes.append([])
                                active = true
                            }
                            let p = drag.location
                            let point = CGPoint(x: min(1, max(0, p.x / side)), y: min(1, max(0, p.y / side)))
                            drawing.strokes[drawing.strokes.count - 1].append(point)
                        }
                        .onEnded { _ in active = false })
                    .focusable()
                    .onKeyPress(keys: [.upArrow, .downArrow, .leftArrow, .rightArrow]) { key in
                        guard !active && !busy else { return .ignored }
                        let dx: CGFloat = key.key == .leftArrow ? -1 : key.key == .rightArrow ? 1 : 0
                        let dy: CGFloat = key.key == .upArrow ? -1 : key.key == .downArrow ? 1 : 0
                        drawing.move(dx: dx, dy: dy, draw: key.modifiers.contains(.shift))
                        AccessibilityNotification.Announcement(drawing.hint).post()
                        return .handled
                    }
                    .accessibilityLabel(Words.draw.label)
                    .accessibilityHint(drawing.hint)
                    .accessibilityValue(drawing.strokes.isEmpty ? Words.native.blank : Words.native.drawing)
                }
                .aspectRatio(1, contentMode: .fit)
                .padding(16)
                .background {
                    let edge = UnevenRoundedRectangle(topLeadingRadius: 24, bottomLeadingRadius: 16,
                                                      bottomTrailingRadius: 22, topTrailingRadius: 14)
                    edge.fill(Ink.blueFrost)
                        .overlay(edge.strokeBorder(Ink.inkChimney, lineWidth: 3))
                        .background(edge.fill(Ink.inkChimney).offset(x: 7, y: 7))
                        .rotationEffect(.degrees(1.5))
                }
                .overlay(alignment: .top) {
                    GeometryReader { box in
                        Ink.goldTinsel.border(Ink.inkChimney, width: 3)
                            .frame(width: box.size.width * 0.31, height: 30)
                            .rotationEffect(.degrees(-3))
                            .position(x: box.size.width / 2, y: 7)
                    }
                    .allowsHitTesting(false).accessibilityHidden(true)
                }
                .frame(maxWidth: 512)
                .padding(.bottom, 13)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 16) { tools }
                    VStack(spacing: 16) { tools }
                }
                Button(Words.native.doodle) { active = false; drawing = .doodle }
                    .padding(.top, 6)
                if let usePhoto {
                    Button(Words.native.usePhoto, action: usePhoto)
                        .buttonStyle(SnowButton(fill: Ink.blueFrost))
                }
                if let notice { Text(notice) }
                if failed { Text(Words.native.startFailed) }
            }
            .disabled(busy)
            .padding(.horizontal, 20).padding(.bottom, 32)
            .frame(maxWidth: .infinity)
        }
        // Seven taps on the drawing screen's brand open the local paste control.
        .simultaneousGesture(SpatialTapGesture(count: 7).onEnded { tap in
            if !busy && tap.location.y < 65 { configureKey?() }
        })
        .task(id: busy) {
            guard busy else { return }
            defer { busy = false }
            guard let png = drawing.png() else { failed = true; return }
            do { try await submit(png) }
            catch { if !Task.isCancelled { failed = true } }
        }
    }

    @ViewBuilder private var tools: some View {
        Button(Words.draw.clear) { active = false; drawing = Drawing() }
            .buttonStyle(SnowButton(fill: Ink.cardSnow))
        Button(busy ? Words.loader.loading : failed ? Words.common.retry : Words.native.make) {
            failed = false
            busy = true
        }
        .buttonStyle(SnowButton(fill: Ink.redHolly, icicles: true))
        .disabled(drawing.strokes.isEmpty)
    }
}
