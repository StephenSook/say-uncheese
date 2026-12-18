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
    struct Card {
        let id: String
        let kind: Verdict?
    }

    let cards: [Card]
    private(set) var check: String?
    let guide: String?
    let retry: Bool
    private(set) var counts = [Count]()
    private(set) var problem: String?

    var share: String? {
        guard !counts.isEmpty else { return nil }
        return ([headline] + counts.map { "\($0.label): \($0.value)" }).joined(separator: "\n")
    }

    init(_ receipt: Receipt) {
        cards = (receipt.cards ?? []).filter { !$0.card.isEmpty }.map { item in
            let kind: Verdict? = switch item.state {
            case "released", "sent", "already_sent", "already sent": .sent
            case "rebuilt": .rebuilt
            case "not_rebuilt", "not_rebuilt_yet", "not rebuilt": .notRebuilt
            default: nil
            }
            return Card(id: item.card, kind: kind)
        }
        retry = receipt.takeback == "incomplete"
        (headline, guide) = switch receipt.takeback {
        case "complete", "already_taken_back": (Words.common.takenBack, nil)
        case "no_helpers": (Words.common.takenBack, Words.receipt.guide)
        case "incomplete": (Words.receipt.incomplete, nil)
        case "superseded": (Words.receipt.superseded, nil)
        default: (Words.receipt.unknown, receipt.takeback)
        }
        let pending = receipt.pending ?? 0, unverified = receipt.unverified ?? 0
        // Keep the web's safe integer range before adding or converting to Double.
        func valid(_ value: Int) -> Bool { (0...(1 << 53) - 1).contains(value) }
        guard let n = receipt.N, let k = receipt.K, let f = receipt.F,
              [n, k, f, pending, unverified].allSatisfy(valid),
              k + f + pending + unverified == n else {
            problem = Words.common.guide
            return
        }
        let terms = [k, f] + [pending, unverified].filter { $0 > 0 }
        check = terms.map(String.init).joined(separator: " " + Words.receipt.plus + " ")
            + " " + Words.receipt.equals + " " + String(n)
        counts = [Count(Words.receipt.N, n), Count(Words.receipt.K, k), Count(Words.receipt.F, f)]
        if pending > 0 { counts.append(Count(Words.receipt.pending, pending)) }
        if unverified > 0 { counts.append(Count(Words.receipt.unverified, unverified)) }
        // Zero U or D is the proof, so they show at zero; changed or unchecked items only when present.
        if let s = receipt.S, valid(s) { counts.append(Count(Words.receipt.S, s)) }
        if let u = receipt.U, valid(u) { counts.append(Count(Words.receipt.U, u)) }
        if let c = receipt.U_changed, valid(c), c > 0 { counts.append(Count(Words.receipt.U_changed, c)) }
        if let c = receipt.U_unknown, valid(c), c > 0 { counts.append(Count(Words.receipt.U_unknown, c)) }
        if let d = receipt.D, valid(d) { counts.append(Count(Words.receipt.D, d)) }
    }
}
