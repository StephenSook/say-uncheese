import Foundation

extension APIClient {
    @MainActor
    func startDrawing(_ png: Data,
                      opened: (Workshop) -> Void = { _ in },
                      sleep: (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
                      notice: (String?) -> Void, announce: (String) -> Void) async throws -> Workshop {
        let room = try await openWorkshop(sleep: sleep, notice: notice, announce: announce)
        try Task.checkCancellation()
        opened(room)
        _ = try await picture(png, in: room)
        try Task.checkCancellation()
        try await grant(room)
        try Task.checkCancellation()
        return room
    }

    @MainActor
    private func openWorkshop(sleep: (Duration) async throws -> Void,
                              notice: (String?) -> Void, announce: (String) -> Void) async throws -> Workshop {
        var waiting = false
        defer { if waiting { notice(nil) } }
        while true {
            try Task.checkCancellation()
            do {
                return try await create()
            } catch let error as APIError where error.status == 503 && error.error == "busy" {
                try Task.checkCancellation()
                notice(Words.native.waiting(error.fix))
                if !waiting { announce(Words.draw.busy) }
                waiting = true
                try await sleep(.seconds(10))
            }
        }
    }
}

struct WorkshopCheckIn {
    private let room: Workshop?
    var id: String? { room?.workshop_id }

    init(_ room: Workshop?, foreground: Bool, receiptVisible: Bool) {
        self.room = foreground && !receiptVisible ? room : nil
    }

    @MainActor
    func run(api: APIClient, start: ContinuousClock.Instant = .now,
             sleep: (ContinuousClock.Instant) async throws -> Void = {
                 try await Task.sleep(until: $0, clock: .continuous)
             }, expire: () -> Void = {}, startFailed: (Bool) -> Void = { _ in }) async {
        guard let room else { return }
        let interval = Duration.seconds(45)
        var deadline = start
        while !Task.isCancelled {
            deadline += interval
            do { try await sleep(deadline) } catch { return }
            guard !Task.isCancelled else { return }
            do {
                let state = try await api.receipt(room).state
                guard !Task.isCancelled, state != "done" else { return }
                startFailed(state == "failed")
            } catch let error as APIError where error.status == 401 || error.status == 403 {
                if !Task.isCancelled { expire() }
                return
            } catch {
                // Leave recovery and all visible updates to the event stream.
            }
            if deadline + interval <= .now { deadline = .now }
        }
    }
}
