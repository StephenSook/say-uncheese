import SwiftUI

enum ReceiptRoll {
    static func number(_ value: Int, row: Int, elapsed: Double, reduced: Bool) -> Int {
        let amount = (elapsed - Double(row) * Tokens.Duration.counterStagger) / Tokens.Duration.counterRoll
        return reduced || amount >= 1 ? value : Int(Double(value) * max(0, amount))
    }
}

struct ReceiptView: View {
    let summary: ReceiptSummary
    let checks: [WallState.Check]
    let retry: () -> Void
    var close: () -> Void = {}
    var tiles: [WallState.Tile] = []
    var pictures: [String: UIImage] = [:]
    var open: (OpenedCard) -> Void = { _ in }
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var start: Date?

    var body: some View {
        PillScroll(title: Words.receipt.title) {
            paperCard
                .padding(.horizontal, 20)
            ForEach(tiles) { tile in
                if tile.state == .sent, let image = pictures[tile.version] {
                    Button(Words.native.openCard(tile.number)) {
                        open(OpenedCard(id: tile.version, label: tile.label, image: image, target: .zero))
                    }
                    .padding(.top, 24)
                }
            }
            Button(Words.wall.cards, action: close)
                .keyboardShortcut(.cancelAction)
                .padding(.vertical, 28)
        }
        .accessibilityAction(.escape, close)
    }

    private var paperCard: some View {
        VStack(spacing: 12) {
            Text(summary.headline)
                .font(.custom("ProtestRiot-Regular", size: 35, relativeTo: .largeTitle))
                .padding(19)
                .frame(maxWidth: .infinity)
                .background(Ink.greenPine)
                .overlay(alignment: .bottom) { Ink.inkChimney.frame(height: 3) }
            if summary.retry { Button(Words.common.retry, action: retry) }
            if let guide = summary.guide { Text(guide) }
            if let problem = summary.problem {
                Text(problem).bold().foregroundStyle(Ink.textBerry)
                    .onAppear { AccessibilityNotification.Announcement(problem).post() }
            }
            if let check = summary.check {
                TimelineView(.animation(paused: reduced || start == nil)) { frame in
                    totals(elapsed: frame.date.timeIntervalSince(start ?? frame.date))
                }
                .task(id: check) {
                    guard !reduced else { return }
                    start = .now
                    let delay = Double(summary.counts.count - 1) * Tokens.Duration.counterStagger
                    do { try await Task.sleep(for: .seconds(delay + Tokens.Duration.counterRoll)) }
                    catch { return }
                    start = nil
                }
                .onChange(of: reduced) { _, still in if still { start = nil } }
                Text(check).font(.script)
            }
            if !checks.isEmpty {
                Text(Words.receipt.checks).font(.custom("ProtestRiot-Regular", size: 17))
                ForEach(checks, id: \.label) { row in
                    let stamps = ForEach(row.stamps, id: \.kind) { stamp in
                        HStack(spacing: 6) {
                            VerdictStamp(stamp.kind)
                            if let count = stamp.multiplier { Text(count).fixedSize() }
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(stamp.label)
                    }
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 9) {
                            Text(row.label).bold()
                            Spacer(minLength: 0)
                            stamps
                        }
                        VStack(alignment: .leading, spacing: 9) {
                            Text(row.label).bold()
                            StampRows { stamps }
                        }
                    }
                    .padding(.horizontal, 19)
                }
            }
            ForEach(summary.cards, id: \.label) { card in
                HStack {
                    if let plain = card.plain { PlainArt(item: plain).frame(width: 36, height: 36) }
                    Text(card.label)
                    Spacer()
                    if let kind = card.kind { VerdictStamp(kind) }
                    else { Text(card.detail) }
                }
                .padding(.top, 12)
                .overlay(alignment: .top) {
                    Line().stroke(style: .init(lineWidth: 2, dash: [5])).frame(height: 1)
                }
                .padding(.horizontal, 16)
                .accessibilityElement(children: .combine)
            }
            if let text = summary.share { ShareLink(item: text) }
        }
        .multilineTextAlignment(.center)
        .padding(.bottom, 20)
        .frame(maxWidth: 544)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .paper(Ink.paperEggnog, radius: 12)
        .background(RoundedRectangle(cornerRadius: 12).fill(Ink.inkChimney).offset(x: 5, y: 6))
    }

    private func totals(elapsed: Double) -> some View {
        Grid(horizontalSpacing: 10, verticalSpacing: 10) {
            ForEach(0..<((summary.counts.count + 1) / 2), id: \.self) { row in
                GridRow {
                    box(row * 2, elapsed)
                    if row * 2 + 1 < summary.counts.count { box(row * 2 + 1, elapsed) }
                }
            }
        }
        .padding(.horizontal, 19).padding(.top, 4)
    }

    private func box(_ index: Int, _ elapsed: Double) -> some View {
        let count = summary.counts[index]
        let value = ReceiptRoll.number(count.value, row: index, elapsed: elapsed,
                                       reduced: reduced || start == nil)
        return VStack(spacing: 0) {
            Text(String(value)).font(.custom("ProtestRiot-Regular", size: 48, relativeTo: .largeTitle))
                .lineLimit(1).minimumScaleFactor(0.25)
            Text(count.label).font(.custom("ShantellSans-Light", size: 16).bold())
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.vertical, 10).padding(.horizontal, 6)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottom)
        .paper(fill(index), radius: 7)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(count.label)
        .accessibilityValue(String(count.value))
    }

    private func fill(_ index: Int) -> Color {
        switch index {
        case 0: Ink.blueFrost
        case 1: Ink.greenPine
        case 2: Ink.goldTinsel
        default: Ink.cardSnow
        }
    }

}

/// The dashed cut line between receipt rows and above the take-back bar.
struct Line: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.line([(0,0),(rect.width,0)])
        return p
    }
}
