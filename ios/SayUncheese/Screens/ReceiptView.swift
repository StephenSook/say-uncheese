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
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewState private var start: Date?

    var body: some View {
        VStack(spacing: 12) {
            Text(summary.headline)
                .font(.display)
                .foregroundStyle(Ink.paperEggnog)
                .padding(16)
                .frame(maxWidth: .infinity)
                .background(Ink.nightSpruce)
                .accessibilityAddTraits(.isHeader)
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
                Text(Words.receipt.checks).bold().accessibilityAddTraits(.isHeader)
                ForEach(checks, id: \.label) { row in
                    VStack(alignment: .leading, spacing: 9) {
                        Text(row.label)
                        StampRows {
                            ForEach(row.stamps, id: \.kind) { stamp in
                                HStack(spacing: 6) {
                                    VerdictStamp(stamp.kind)
                                    if let count = stamp.multiplier { Text(count).fixedSize() }
                                }
                                .accessibilityElement(children: .ignore)
                                .accessibilityLabel(stamp.label)
                            }
                        }
                    }
                    .padding(.horizontal, 16)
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
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 10)], spacing: 10) {
            ForEach(Array(summary.counts.enumerated()), id: \.element.id) { index, count in
                let value = ReceiptRoll.number(count.value, row: index, elapsed: elapsed,
                                               reduced: reduced || start == nil)
                VStack {
                    Text(String(value)).font(.custom("ProtestRiot-Regular", size: 48, relativeTo: .largeTitle))
                        .lineLimit(1).minimumScaleFactor(0.25)
                    Text(count.label).bold()
                }
                .padding(8)
                .frame(maxWidth: .infinity)
                .paper(fill(index), radius: 7)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(count.label)
                .accessibilityValue(String(count.value))
            }
        }.padding(.horizontal, 16)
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
