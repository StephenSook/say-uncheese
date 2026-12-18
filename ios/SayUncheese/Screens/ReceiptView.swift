import SwiftUI

struct ReceiptView: View {
    let summary: ReceiptSummary
    let retry: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Label(summary.headline, systemImage: summary.icon)
                .font(.display)
                .foregroundStyle(Ink.paperEggnog)
                .padding(16)
                .frame(maxWidth: .infinity)
                .paper(Ink.nightSpruce)
                .accessibilityAddTraits(.isHeader)
            if let guide = summary.guide { Text(guide) }
            if let problem = summary.problem {
                Stamp(problem, "exclamationmark.triangle", Ink.goldTinsel)
            }
            ForEach(summary.counts) { count in
                HStack(alignment: .firstTextBaseline) {
                    Text(count.label)
                    Spacer()
                    Text(String(count.value)).bold().fixedSize()
                }
                .accessibilityElement(children: .combine)
            }
            if summary.retry { Button(Words.common.retry, action: retry) }
            if let text = summary.share {
                ShareLink(item: text) { Label("Share", systemImage: "square.and.arrow.up") }
                    .accessibilityLabel("Share")
            }
        }
        .padding(16)
        .paper(Ink.cardSnow)
    }
}
