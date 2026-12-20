extension WallState {
    struct Check {
        struct Stamp {
            let kind: Verdict
            let count: Int
            var multiplier: String? { count > 1 ? Words.native.multiplier(count) : nil }
            var label: String { count > 1 ? Words.native.counted(kind.word, count) : kind.word }
        }

        let label: String
        let stamps: [Stamp]
    }

    var checks: [Check] {
        let rows: [(String, [HelperFact])] = [
            (Words.native.openDownload, [.cut, .notCut, .noneOpen]),
            (Words.native.newRequest, [.denied, .notDenied, .fetchUnchecked]),
            (Words.native.accessAgain, [.refused, .allowed, .regrantUnchecked])
        ]
        return rows.compactMap { label, results in
            let stamps = results.compactMap { fact -> Check.Stamp? in
                let count = facts.values.filter { $0.contains(fact) }.count
                guard count > 0, let kind = fact.verdict else { return nil }
                return Check.Stamp(kind: kind, count: count)
            }
            return stamps.isEmpty ? nil : Check(label: label, stamps: stamps)
        }
    }
}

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
        let label: String
        let plain: PlainItem?
        let kind: Verdict?
        let detail: String
    }

    let cards: [Card]
    private(set) var check: String?
    let guide: String?
    let retry: Bool
    private(set) var counts = [Count]()
    private(set) var problem: String?

    var share: String? {
        guard !counts.isEmpty else { return nil }
        let lines = counts.map { Words.native.count($0.label, $0.value) }
        return ([headline] + lines).joined(separator: "\n")
    }

    init(_ receipt: Receipt) {
        let replacements = Set((receipt.rows ?? []).map(\.replacement))
        let originals = (receipt.cards ?? []).filter { !$0.card.isEmpty && !replacements.contains($0.card) }
        cards = originals.enumerated().map { index, item in
            let plain = PlainItem(item.template)
            var state = item.state
            var rowResult: String?
            if state == "failed", let row = receipt.rows?.first(where: { $0.original == item.card }) {
                if let replacement = receipt.cards?.first(where: { $0.card == row.replacement }) {
                    state = replacement.state
                } else {
                    rowResult = row.status
                }
            }
            let kind: Verdict? = switch state {
            case "released", "sent", "already_sent", "already sent": .sent
            case "rebuilt": .rebuilt
            case "not_rebuilt", "not_rebuilt_yet", "not rebuilt": .notRebuilt
            case "failed":
                switch rowResult {
                case "passed": .rebuilt
                case "failed": .notRebuilt
                case nil: .notMade
                default: nil
                }
            case "unchanged": .unchanged
            case "changed": .changed
            case "unknown": plain == nil ? nil : .unchecked
            default: nil
            }
            let detail = switch rowResult ?? state {
            case "pending": Words.receipt.pending
            case "unverified": Words.receipt.unverified
            default: Words.receipt.unknown
            }
            return Card(label: plain?.label ?? Words.wall.card + " " + String(index + 1),
                        plain: plain, kind: kind, detail: detail)
        }
        let n = receipt.N ?? -1, k = receipt.K ?? -1, f = receipt.F ?? -1
        let pending = receipt.pending ?? -1, unverified = receipt.unverified ?? -1
        // Keep the web's safe integer range before adding or converting to Double.
        func valid(_ value: Int) -> Bool { (0...(1 << 53) - 1).contains(value) }
        let balanced = [n, k, f, pending, unverified].allSatisfy(valid)
            && k + f + pending + unverified == n
        guard balanced else {
            headline = Words.receipt.incomplete
            guide = receipt.takeback == nil ? receipt.state : nil
            retry = true
            problem = Words.common.guide
            return
        }
        let settled = pending == 0 && unverified == 0
        switch receipt.takeback {
        case "complete", "already_taken_back", "no_helpers":
            headline = settled ? Words.common.takenBack : Words.receipt.incomplete
            retry = !settled
            guide = receipt.takeback == "no_helpers" ? Words.receipt.guide : nil
        case "incomplete":
            (headline, guide, retry) = (Words.receipt.incomplete, nil, true)
        case "superseded":
            (headline, guide, retry) = (Words.receipt.superseded, nil, false)
        default:
            (headline, guide, retry) = (Words.receipt.unknown, receipt.takeback, false)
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
