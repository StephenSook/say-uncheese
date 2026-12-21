enum HoldState {
    case idle, holding, asking, confirmed

    init() { self = .idle }

    mutating func begin() { self = .holding }
    mutating func ask() { self = .asking }
    mutating func cancel() { self = .idle }

    mutating func advance(elapsed: Double, haptic: () -> Void, confirm: () -> Void) {
        guard self == .holding, elapsed >= Tokens.Duration.holdConfirm else { return }
        finish(haptic, confirm)
    }

    mutating func accept(haptic: () -> Void, confirm: () -> Void) {
        guard self == .asking else { return }
        finish(haptic, confirm)
    }

    private mutating func finish(_ haptic: () -> Void, _ confirm: () -> Void) {
        self = .confirmed
        haptic()
        confirm()
    }
}

extension HoldState {
    static func offersConfirm(after elapsed: Double) -> Bool { elapsed < WebTiming.tapLimit }
    static func canAccept(after elapsed: Double) -> Bool { elapsed < WebTiming.confirmWindow }

    static func ring(_ elapsed: Double, reduced: Bool) -> Double {
        let fraction = min(1, max(0, elapsed / Tokens.Duration.holdConfirm))
        return reduced ? (fraction * 4).rounded(.down) / 4 : fraction
    }
}
