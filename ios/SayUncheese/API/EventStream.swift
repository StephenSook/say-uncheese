import Foundation

struct EventStream: Sendable {
    let api: APIClient
    let workshop: Workshop

    enum Action { case follow, hold, card, receipt, recover }

    enum Failure: Error { case receipt, takeback, broken }

    @MainActor
    func load(_ action: Action, after: Int, receive: (WorkshopEvent) -> Void) async throws -> Receipt {
        func read() async throws -> Receipt {
            do { return try await api.receipt(workshop) }
            catch { throw Failure.receipt }
        }
        if action != .follow {
            let current = try await read()
            // A hold can follow a busy reply before the helpers started.
            let makingCards = action == .hold && current.state == "granting"
            guard action != .recover, makingCards || current.state == "ready" || current.state == "failed" else {
                return current
            }
            try Task.checkCancellation()
            do { _ = try await api.takeback(workshop) }
            catch { throw Failure.takeback }
        }
        do { try await follow(after: after, receive: receive) }
        catch { throw Failure.broken }
        return try await read()
    }

    @MainActor
    func follow(after: Int, receive: (WorkshopEvent) -> Void) async throws {
        var last = after
        var checkingBacklog = false
        var failures = 0
        let decoder = JSONDecoder()
        while !Task.isCancelled {
            do {
                let bytes = try await api.events(workshop, after: last, wait: checkingBacklog ? 0 : 20)
                let start = last
                defer { bytes.task.cancel() }
                for try await line in bytes.lines {
                    try Task.checkCancellation()
                    let event = try decoder.decode(WorkshopEvent.self, from: Data(line.utf8))
                    guard event.seq > last else { continue }
                    guard event.seq == last + 1 else { throw URLError(.cannotParseResponse) }
                    receive(event)
                    last = event.seq
                    failures = 0
                    checkingBacklog = false
                    if case .receipt(let result) = event.data {
                        if ["complete", "already_taken_back"].contains(result.status) { return }
                        // An earlier receipt may have a retry already in the log.
                        checkingBacklog = true
                        break
                    }
                }
                if checkingBacklog {
                    if last == start { return }
                    continue
                }
                // Only an advancing cursor resets the reconnect budget.
            } catch {
                try Task.checkCancellation()
                if let status = (error as? APIError)?.status, (400..<500).contains(status) { throw error }
                failures += 1
                if failures > 3 { throw error }
            }
            try await Task.sleep(for: .milliseconds(500 << max(0, failures - 1)))
        }
        throw CancellationError()
    }
}
