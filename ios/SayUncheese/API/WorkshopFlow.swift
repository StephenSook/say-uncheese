import Foundation

extension APIClient {
    @MainActor
    func startDrawing(_ png: Data,
                      sleep: (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
                      notice: (String?) -> Void, announce: (String) -> Void) async throws -> Workshop {
        let room = try await openWorkshop(sleep: sleep, notice: notice, announce: announce)
        try Task.checkCancellation()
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
                notice(error.fix ?? Words.draw.busy)
                if !waiting { announce(Words.draw.busy) }
                waiting = true
                try await sleep(.seconds(10))
            }
        }
    }
}
