import Foundation

struct Workshop: Codable, Sendable {
    let workshop_id, token: String
    let announcements = WallAnnouncements()

    enum CodingKeys: CodingKey { case workshop_id, token }
}

struct Picture: Codable { let asset_id: String }
struct Approval: Codable { let approved: Bool }
struct Health: Codable { let ok: Bool }
struct Status: Codable { let workshops_open: Int }
struct Numbers: Codable { let cards_made, takebacks_completed, workshops_open: Int }
struct Takeback: Codable { let revision: Int?; let status: String }

struct APIError: Codable, Error {
    let error: String
    let fix: String?
    var status: Int?
}

struct Receipt: Codable, Sendable {
    static func validID(_ id: String) -> Bool {
        guard let number = Int(id.dropFirst()), number > 0, number < (1 << 53) else { return false }
        return id == "c\(number)"
    }

    struct Row: Codable {
        let old_version_id, replacement_version_id, withdrawal_revision: Int
        let sent_revision: Int?
        let release_check: Bool?
        let status: String

        var original: String { "c\(old_version_id)" }
        var replacement: String { "c\(replacement_version_id)" }
    }

    struct Sent: Codable { let version_id, sent_revision: Int }
    struct Unrelated: Codable {
        let version_id: Int
        let snapshot_digest, current_digest: String?
        let status: String
    }

    struct Card: Codable {
        let card, state: String
        let template: String?
    }

    let sender_name: String?
    let state: String
    var takeback: String?
    var N, K, F, failed, pending, unverified, S, D, U, U_changed, U_unknown: Int?
    let rows: [Row]?
    let S_rows: [Sent]?
    let U_rows: [Unrelated]?
    let U_candidates: [Int]?
    let cards: [Card]?
}

struct AccessRequest: Codable, Equatable, Identifiable {
    let request, helper, method, host, path, binary: String
    var id: String { request }
}

enum HelperFact: String, Codable, CaseIterable {
    case policy = "policy.loaded"
    case cut = "download.cut"
    case noneOpen = "download.none_open"
    case notCut = "download.not_cut"
    case denied = "fetch.denied"
    case notDenied = "fetch.not_denied"
    case fetchUnchecked = "fetch.could_not_check"
    case refused = "regrant.refused"
    case allowed = "regrant.allowed"
    case regrantUnchecked = "regrant.could_not_check"
    case noneUnsent = "card.none_unsent"
}

struct WorkshopEvent: Codable, Equatable, Sendable {
    struct Queue: Codable, Equatable {
        let card, helper, template: String
        let picture: Bool
    }

    struct Grant: Codable, Equatable { let request, helper: String }
    struct Progress: Codable, Equatable { let card, helper: String }
    struct Release: Codable, Equatable { let card, recipient: String }
    struct Revision: Codable, Equatable { let revision: Int }
    struct Replacement: Codable, Equatable { let card, replaces: String }
    struct Failure: Codable, Equatable { let card, replaces, reason: String }
    struct Result: Codable, Equatable { let status: String }
    struct Helpers: Codable, Equatable { let helpers: [String] }
    struct Helper: Codable, Equatable { let helper: String }
    struct OwnerStart: Codable, Equatable {}
    struct ModelCheck: Codable, Equatable {
        let passed: Bool
        let model: String
        let elapsed_ms: Int
    }
    struct PhotoRefusal: Codable, Equatable { let reason: String }
    struct PhotoSize: Codable, Equatable { let width, height: Int }

    enum Payload: Equatable, Sendable {
        case ownerStarted(OwnerStart), ownerModelCheck(ModelCheck)
        case ownerPhotoRefused(PhotoRefusal), ownerPhotoAccepted(PhotoSize)
        case ready(Helpers), requested(AccessRequest), granted(Grant), queued(Queue)
        case fetching(Progress), made(Progress), failed(Progress), released(Release), committed(Revision)
        case fact(HelperFact, Helper), rebuilt(Replacement), notRebuilt(Failure), receipt(Result)
        case unknown(String)
    }

    let seq: Int
    let time: String
    let name: String
    let data: Payload
    var isOwnerEvent: Bool { name.hasPrefix("owner.") }

    enum CodingKeys: CodingKey { case seq, time, name, data }

    // The ISO format style normalizes impossible days into the next month.
    private static let timestamp: DateFormatter = {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.dateFormat = "yyyy-MM-dd'T'HH:mm:ssXXXXX"
        format.isLenient = false
        return format
    }()

    init(from decoder: Decoder) throws {
        let row = try decoder.container(keyedBy: CodingKeys.self)
        seq = try row.decode(Int.self, forKey: .seq)
        guard seq > 0 else {
            throw DecodingError.dataCorruptedError(forKey: .seq, in: row, debugDescription: "Invalid event sequence")
        }
        time = try row.decode(String.self, forKey: .time)
        name = try row.decode(String.self, forKey: .name)
        // Keep a readable envelope even if its date or payload is bad.
        let pattern = #/[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})/#
        guard time.wholeMatch(of: pattern) != nil,
              Self.timestamp.date(from: time.replacing(#/\.[0-9]+/#, with: "")) != nil else {
            data = .unknown(name)
            return
        }
        data = (try? Self.payload(name, row)) ?? .unknown(name)
    }

    private static func payload(_ name: String, _ row: KeyedDecodingContainer<CodingKeys>) throws -> Payload {
        func body<T: Decodable>() throws -> T { try row.decode(T.self, forKey: .data) }
        switch name {
        case "owner.started": return .ownerStarted(try body())
        case "owner.model_check": return .ownerModelCheck(try body())
        case "owner.photo_refused": return .ownerPhotoRefused(try body())
        case "owner.photo_accepted": return .ownerPhotoAccepted(try body())
        case "workshop.ready": return .ready(try body())
        case "access.requested": return .requested(try body())
        case "grant.loaded": return .granted(try body())
        case "card.queued": return .queued(try body())
        case "card.fetching": return .fetching(try body())
        case "card.made": return .made(try body())
        case "card.failed": return .failed(try body())
        case "card.released": return .released(try body())
        case "takeback.committed": return .committed(try body())
        case "card.rebuilt": return .rebuilt(try body())
        case "card.not_rebuilt": return .notRebuilt(try body())
        case "receipt.ready": return .receipt(try body())
        default:
            guard let fact = HelperFact(rawValue: name) else { return .unknown(name) }
            return .fact(fact, try body())
        }
    }

    func encode(to encoder: Encoder) throws {
        var row = encoder.container(keyedBy: CodingKeys.self)
        try row.encode(seq, forKey: .seq)
        try row.encode(time, forKey: .time)
        try row.encode(name, forKey: .name)
        let value: any Encodable = switch data {
        case .ownerStarted(let v): v
        case .ownerModelCheck(let v): v
        case .ownerPhotoRefused(let v): v
        case .ownerPhotoAccepted(let v): v
        case .ready(let v): v
        case .requested(let v): v
        case .granted(let v): v
        case .queued(let v): v
        case .fetching(let v), .made(let v), .failed(let v): v
        case .released(let v): v
        case .committed(let v): v
        case .fact(_, let v): v
        case .rebuilt(let v): v
        case .notRebuilt(let v): v
        case .receipt(let v): v
        case .unknown: [String: String]()
        }
        try row.encode(value, forKey: .data)
    }
}
