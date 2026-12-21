import Foundation

struct EventStream: Sendable {
    let api: APIClient
    let workshop: Workshop

    enum Action { case follow, hold, card, receipt, recover }

    enum Failure: Error {
        case receipt, takeback, broken, expired, stuck

        static func classify(_ error: Error, fallback: Self) -> Self {
            let code = (error as? APIError)?.status
            return code == 401 || code == 403 ? .expired : fallback
        }
    }

    private func read() async throws -> Receipt {
        do { return try await api.receipt(workshop) }
        catch { throw Failure.classify(error, fallback: .receipt) }
    }

    @MainActor
    func settle(sleep: (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) async throws -> Receipt {
        while !Task.isCancelled {
            do {
                let room = try await read()
                if ["ready", "failed", "done"].contains(room.state) { return room }
            } catch Failure.receipt {
                // The connection may still be down. Keep the session until it expires.
            }
            try await sleep(.seconds(2))
        }
        throw CancellationError()
    }

    @MainActor
    func load(_ action: Action, after: Int, receiptSeen: Bool = false,
              onResume: () -> Void = {}, onLostReply: () -> Void = {},
              receive: @escaping @MainActor @Sendable (WorkshopEvent) -> Void) async throws -> Receipt {
        let sendTakeback = action == .hold || action == .card || action == .receipt
        if action == .recover {
            let current = try await read()
            try Task.checkCancellation()
            if current.state != "taking_back" {
                // An incomplete take-back can leave the room ready or failed again.
                if current.state == "done" || current.takeback != nil || receiptSeen { return current }
                onResume()
            }
        } else if sendTakeback {
            let current = try await read()
            if current.state == "taking_back" { throw Failure.takeback }
            // A hold can follow a busy reply before the helpers started.
            let makingCards = action == .hold && current.state == "granting"
            guard makingCards || current.state == "ready" || current.state == "failed" else { return current }
        }
        try Task.checkCancellation()
        var ready = false
        var cursor = after
        let apply: @MainActor @Sendable (WorkshopEvent) -> Void = { event in
            cursor = event.seq
            if case .receipt = event.data { ready = true }
            receive(event)
        }
        // Events arrive while the POST is running. Keep both tasks in the same visit.
        let lostReply = try await withThrowingTaskGroup(of: Bool.self) { group in
            group.addTask {
                do { try await follow(after: after, receive: apply) }
                catch { throw Failure.classify(error, fallback: .broken) }
                return true
            }
            if sendTakeback {
                group.addTask {
                    try Task.checkCancellation()
                    do { _ = try await api.takeback(workshop) }
                    catch { throw Failure.classify(error, fallback: .takeback) }
                    return false
                }
            }
            do {
                for try await streamEnded in group where streamEnded {
                    // The receipt event is enough, even if the POST never answers.
                    group.cancelAll()
                    break
                }
                return false
            } catch Failure.takeback {
                group.cancelAll()
                if !ready && !Task.isCancelled { onLostReply() }
                return true
            }
        }
        if lostReply && !ready {
            guard action == .card || action == .receipt else { throw Failure.takeback }
            try Task.checkCancellation()
            let room = try await settle()
            // Only a fresh poll after the room stops can rule out a late result.
            do { try await follow(after: cursor, backlogOnly: true, receive: apply) }
            catch { throw Failure.classify(error, fallback: .broken) }
            if !ready {
                guard room.state == "done" else { throw Failure.stuck }
                return room
            }
        }
        return try await read()
    }

    @MainActor
    func follow(after: Int, backlogOnly: Bool = false, receive: @MainActor (WorkshopEvent) -> Void) async throws {
        var last = after
        var checkingBacklog = backlogOnly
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
                    checkingBacklog = backlogOnly
                    if case .receipt(let result) = event.data {
                        if ["complete", "already_taken_back", "no_helpers"].contains(result.status) { return }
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
