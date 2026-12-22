import Combine
import Foundation

@MainActor
final class OwnerFlow: ObservableObject {
    enum Stage { case idle, consent, picker, sending, refused, failed }
    @Published private(set) var stage = Stage.idle
    @Published private(set) var available = false
    private let origin: URL
    private let store: any OwnerTokenStore
    private var refusedRoom: Workshop?

    init(origin: URL, store: (any OwnerTokenStore)? = nil) {
        self.origin = origin
        self.store = store ?? OwnerKeychain(origin: origin)
        refresh()
    }

    var message: String? {
        switch stage {
        case .refused: Words.native.photoRefused
        case .failed: Words.native.photoFailed
        default: nil
        }
    }

    private func valid(_ token: String) -> Bool {
        !token.isEmpty && token.utf8.allSatisfy { (33...126).contains($0) }
    }

    func refresh() {
        available = store.read().map(valid) ?? false
    }

    func paste(_ value: String) -> Bool {
        let token = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard valid(token), store.save(token) else { return false }
        refresh()
        return available
    }

    func remove() -> Bool {
        guard store.remove() else { return false }
        refresh()
        cancel()
        return !available
    }

    func begin() {
        refresh()
        if available && stage == .idle { stage = .consent }
    }

    func confirm() {
        if stage == .consent && available { stage = .picker }
    }

    func cancel() {
        refusedRoom = nil
        stage = .idle
    }

    func drawInstead() -> Workshop? {
        defer { cancel() }
        return refusedRoom
    }

    func upload(using api: APIClient, load: () async throws -> Data) async -> (workshop: Workshop, jpeg: Data)? {
        guard stage == .picker, api.baseURL == origin else { return nil }
        refresh()
        guard available else { cancel(); return nil }
        stage = .sending
        do {
            let jpeg = try await load()
            try Task.checkCancellation()
            guard stage == .sending, let token = store.read(), valid(token) else {
                throw URLError(.userAuthenticationRequired)
            }
            let room = try await api.createOwner(origin: origin, token: token)
            try Task.checkCancellation()
            let result = try await api.uploadPhoto(jpeg, in: room)
            try Task.checkCancellation()
            guard stage == .sending else { return nil }
            if result == .refused {
                refusedRoom = room
                stage = .refused
                return nil
            }
            stage = .idle
            return (room, jpeg)
        } catch {
            if stage == .sending { stage = Task.isCancelled ? .idle : .failed }
            return nil
        }
    }
}
