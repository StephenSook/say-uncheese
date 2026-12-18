import Foundation

struct EventStream: Sendable {
    let api: APIClient
    let workshop: Workshop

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
                // A long poll can end normally without any new events.
                failures = 0
            } catch {
                try Task.checkCancellation()
                if let status = (error as? APIError)?.status, (400..<500).contains(status) { throw error }
                failures += 1
                if failures >= 5 { throw error }
            }
            try await Task.sleep(for: .milliseconds(500 << max(0, failures - 1)))
        }
        throw CancellationError()
    }
}
