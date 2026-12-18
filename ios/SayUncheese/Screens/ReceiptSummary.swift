struct ReceiptSummary {
    struct Count: Identifiable {
        let label: String
        let value: Int
        var id: String { label }

        init(_ label: String, _ value: Int) {
            self.label = label
            self.value = value
        }
    }

    let headline: String
    let icon: String
    let guide: String?
    let retry: Bool
    private(set) var counts = [Count]()
    private(set) var problem: String?

    var share: String? {
        guard !counts.isEmpty else { return nil }
        return ([headline] + counts.map { "\($0.label): \($0.value)" }).joined(separator: "\n")
    }

    init(_ receipt: Receipt) {
        guide = receipt.takeback == "no_helpers" ? Words.receipt.guide : nil
        retry = receipt.takeback == "incomplete"
        (headline, icon) = switch receipt.takeback {
        case "complete", "already_taken_back", "no_helpers": (Words.common.takenBack, "checkmark.seal.fill")
        case "incomplete": (Words.receipt.incomplete, "exclamationmark.triangle.fill")
        case "superseded": (Words.receipt.superseded, "arrow.triangle.2.circlepath")
        default: (Words.receipt.unknown, "questionmark.circle")
        }
        guard let n = receipt.N, let k = receipt.K, let f = receipt.F else {
            problem = Words.receipt.unknown
            return
        }
        guard n >= 0, k >= 0, f >= 0, k <= n, n - k == f else {
            problem = Words.common.guide
            return
        }
        guard let s = receipt.S, let d = receipt.D, let u = receipt.U else {
            problem = Words.receipt.unknown
            return
        }
        counts = [
            Count(Words.receipt.N, n), Count(Words.receipt.K, k), Count(Words.receipt.F, f),
            Count("Sent before withdrawal", s), Count("Old photos sent after withdrawal", d),
            Count("Other items unchanged", u)
        ]
        if let pending = receipt.pending, pending > 0 { counts.append(Count(Words.receipt.pending, pending)) }
        if let unverified = receipt.unverified, unverified > 0 {
            counts.append(Count(Words.receipt.unverified, unverified))
        }
    }
}
