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
