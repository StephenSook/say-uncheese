import Foundation

struct Workshop: Codable, Sendable {
    let workshop_id, token: String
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
    struct Row: Codable {
        let old_version_id, replacement_version_id, withdrawal_revision: Int
        let sent_revision: Int?
        let release_check: Bool?
        let status: String
    }

    struct Sent: Codable { let version_id, sent_revision: Int }
    struct Unrelated: Codable {
        let version_id: Int
        let snapshot_digest, current_digest: String?
        let status: String
    }

    struct Card: Codable { let card, state: String }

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
    // replaces names the original card; older payloads without it name the card itself.
    struct Failure: Codable, Equatable { let card, reason: String; let replaces: String? }
    struct Result: Codable, Equatable { let status: String }
    struct Helpers: Codable, Equatable { let helpers: [String] }
    struct Helper: Codable, Equatable { let helper: String }

    enum Payload: Equatable, Sendable {
        case ready(Helpers), requested(AccessRequest), granted(Grant), queued(Queue)
        case fetching(Progress), made(Progress), released(Release), committed(Revision)
        case fact(HelperFact, Helper), rebuilt(Replacement), notRebuilt(Failure), receipt(Result)
        case unknown(String)
    }

    let seq: Int
    let time: String?
    let name: String
    let data: Payload

    enum CodingKeys: CodingKey { case seq, time, name, data }

    init(from decoder: Decoder) throws {
        let row = try decoder.container(keyedBy: CodingKeys.self)
        seq = try row.decode(Int.self, forKey: .seq)
        time = try row.decodeIfPresent(String.self, forKey: .time)
        name = try row.decode(String.self, forKey: .name)
        func body<T: Decodable>() throws -> T { try row.decode(T.self, forKey: .data) }
        switch name {
        case "workshop.ready": data = .ready(try body())
        case "access.requested": data = .requested(try body())
        case "grant.loaded": data = .granted(try body())
        case "card.queued": data = .queued(try body())
        case "card.fetching": data = .fetching(try body())
        case "card.made": data = .made(try body())
        case "card.released": data = .released(try body())
        case "takeback.committed": data = .committed(try body())
        case "card.rebuilt": data = .rebuilt(try body())
        case "card.not_rebuilt": data = .notRebuilt(try body())
        case "receipt.ready": data = .receipt(try body())
        default:
            if let fact = HelperFact(rawValue: name) {
                data = .fact(fact, try body())
            } else {
                data = .unknown(name)
            }
        }
    }

    func encode(to encoder: Encoder) throws {
        var row = encoder.container(keyedBy: CodingKeys.self)
        try row.encode(seq, forKey: .seq)
        try row.encodeIfPresent(time, forKey: .time)
        try row.encode(name, forKey: .name)
        let value: any Encodable = switch data {
        case .ready(let v): v
        case .requested(let v): v
        case .granted(let v): v
        case .queued(let v): v
        case .fetching(let v), .made(let v): v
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
