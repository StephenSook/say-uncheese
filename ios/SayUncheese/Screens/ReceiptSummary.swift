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
        // The ledger rule: every replacement is passed, failed, pending or unverified.
        let pending = receipt.pending ?? 0, unverified = receipt.unverified ?? 0
        guard n >= 0, k >= 0, f >= 0, pending >= 0, unverified >= 0, k + f + pending + unverified == n else {
            problem = Words.common.guide
            return
        }
        counts = [Count(Words.receipt.N, n), Count(Words.receipt.K, k), Count(Words.receipt.F, f)]
        if pending > 0 { counts.append(Count(Words.receipt.pending, pending)) }
        if unverified > 0 { counts.append(Count(Words.receipt.unverified, unverified)) }
        // Zero U or D is the proof, so they show at zero; changed or unchecked items only when present.
        if let s = receipt.S, s >= 0 { counts.append(Count(Words.receipt.S, s)) }
        if let u = receipt.U, u >= 0 { counts.append(Count(Words.receipt.U, u)) }
        if let c = receipt.U_changed, c > 0 { counts.append(Count(Words.receipt.U_changed, c)) }
        if let c = receipt.U_unknown, c > 0 { counts.append(Count(Words.receipt.U_unknown, c)) }
        if let d = receipt.D, d >= 0 { counts.append(Count(Words.receipt.D, d)) }
    }
}
