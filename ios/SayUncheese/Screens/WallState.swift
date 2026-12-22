import Foundation

enum PlainItem {
    case envelope, tag

    init?(_ template: String?) {
        switch template {
        case "envelope-v1": self = .envelope
        case "tag-v1": self = .tag
        default: return nil
        }
    }

    var label: String { self == .envelope ? Words.wall.envelope : Words.wall.tag }
}

struct WallState: Equatable {
    struct Tile: Identifiable, Equatable {
        enum State { case queued, fetching, made, notMade, sent, rebuilt, notRebuilt }
        let queue: WorkshopEvent.Queue
        let number: Int
        var plain: PlainItem? { PlainItem(queue.template) }
        var label: String { plain?.label ?? Words.wall.card + " " + String(number) }
        var id: String { queue.card }
        var version: String
        var failedVersion: String?
        var state = State.queued
        var originalMade = false
        var reason: String?
        var sticker = StickerState.none
    }

    private(set) var lastSeq = 0
    private(set) var hasVisitEvent = false
    private(set) var helpers = [String]()
    private(set) var requests = [AccessRequest]()
    private(set) var tiles = [Tile]()
    private(set) var facts = [String: [HelperFact]]()
    private(set) var stopped = [String: String]()
    private(set) var revision: Int?
    private(set) var receiptStatus: String?
    var complete: Bool {
        receiptStatus == "complete" || receiptStatus == "already_taken_back" || receiptStatus == "done"
    }

    var failure: EventStream.Failure?
    var sending = false
    var checking = false
    var busy: Bool { sending || checking }

    mutating func beginRequest() -> Bool {
        guard !busy else { return false }
        sending = true
        failure = nil
        return true
    }

    mutating func apply(_ event: WorkshopEvent) {
        guard event.seq == lastSeq + 1 else { return }
        lastSeq = event.seq
        // Owner admission runs before grant, including on a drawing retry.
        if !event.isOwnerEvent { hasVisitEvent = true }
        switch event.data {
        case .ready(let ready):
            guard helpers.isEmpty else { return }
            helpers = ready.helpers
        case .queued(let item):
            guard Receipt.validID(item.card), !hasCard(item.card) else { return }
            tiles.append(Tile(queue: item, number: tiles.count + 1, version: item.card))
        case .requested(let request):
            guard revision == nil, !requests.contains(where: { $0.id == request.id }) else { return }
            requests.append(request)
        case .granted(let grant):
            requests.removeAll { $0.id == grant.request && $0.helper == grant.helper }
        case .fetching(let item), .made(let item), .failed(let item):
            guard let i = tiles.firstIndex(where: { $0.id == item.card && $0.queue.helper == item.helper }),
                  tiles[i].queue.picture, [.queued, .fetching].contains(tiles[i].state) else { return }
            if case .failed = event.data {
                stopped[item.helper] = item.card
                tiles[i].state = .notMade
                requests.removeAll { $0.helper == item.helper }
            } else if case .made = event.data {
                stopped[item.helper] = nil
                tiles[i].originalMade = true
                tiles[i].state = .made
                if revision == nil { tiles[i].sticker = .placed }
            } else { tiles[i].state = .fetching }
        case .released(let release):
            guard let i = tiles.firstIndex(where: { $0.version == release.card || $0.id == release.card }),
                  tiles[i].queue.picture, tiles[i].state != .sent
            else { return }
            tiles[i].version = release.card
            tiles[i].reason = nil
            tiles[i].state = .sent
            let keep = tiles[i].id == release.card && tiles[i].sticker != .none
            tiles[i].sticker = keep ? .kept : .none
        case .committed(let commit):
            guard revision != commit.revision else { return }
            revision = commit.revision
            checking = true
            for i in tiles.indices where tiles[i].queue.picture {
                if tiles[i].sticker == .placed { tiles[i].sticker = .peeled }
                if [.queued, .fetching].contains(tiles[i].state) { tiles[i].state = .notMade }
            }
            facts.removeAll()
            requests.removeAll()
            receiptStatus = nil
        case .fact(let fact, let source):
            guard revision != nil, helpers.contains(source.helper) else { return }
            if receiptStatus != nil && !complete {
                checking = true
                facts.removeAll()
                receiptStatus = nil
            }
            if fact == .policy { facts[source.helper] = nil }
            // Keep each check once, in event order.
            facts[source.helper]?.removeAll { $0.group == fact.group }
            facts[source.helper, default: []].append(fact)
        case .rebuilt(let replacement):
            guard revision != nil, Receipt.validID(replacement.card), !hasCard(replacement.card),
                  let i = unsent(replacement.replaces) else { return }
            markRebuilt(i, version: replacement.card)
        case .notRebuilt(let item):
            guard revision != nil, Receipt.validID(item.card), item.card != item.replaces,
                  let i = unsent(item.replaces),
                  tiles[i].version == item.card || !hasCard(item.card) else { return }
            tiles[i].version = item.replaces
            tiles[i].failedVersion = item.card
            let reason = item.reason.replacingOccurrences(of: "_", with: " ")
            tiles[i].reason = reason == "failed" ? nil : reason.prefix(1).uppercased() + reason.dropFirst()
            tiles[i].state = .notRebuilt
        case .receipt(let result):
            sending = false
            checking = false
            receiptStatus = result.status
            failure = nil
        case .ownerStarted, .ownerModelCheck, .ownerPhotoAccepted, .ownerPhotoRefused, .unknown:
            break
        }
    }

    // A retry can return the new receipt before the stream resumes.
    mutating func reconcile(_ receipt: Receipt) {
        if receipt.state == "done" {
            sending = false
            checking = false
            if !complete { receiptStatus = receipt.state }
        }
        var states = [String: String]()
        for card in receipt.cards ?? [] {
            guard Receipt.validID(card.card), states[card.card] == nil else { return }
            states[card.card] = card.state
        }
        var ids = Set<String>()
        var replacements = [String: String]()
        for row in receipt.rows ?? [] {
            guard Receipt.validID(row.original), Receipt.validID(row.replacement),
                  ids.insert(row.original).inserted, ids.insert(row.replacement).inserted else { return }
            replacements[row.original] = row.replacement
        }
        for i in tiles.indices {
            let tile = tiles[i]
            guard tile.queue.picture, tile.state != .sent,
                  let version = replacements[tile.id] ?? tile.failedVersion,
                  (states[version] ?? states[tile.id]) == "rebuilt",
                  !hasCard(version) else { continue }
            markRebuilt(i, version: version)
        }
    }

    private mutating func markRebuilt(_ index: Int, version: String) {
        tiles[index].version = version
        tiles[index].failedVersion = nil
        tiles[index].reason = nil
        tiles[index].state = .rebuilt
    }

    private func hasCard(_ id: String) -> Bool {
        tiles.contains { $0.id == id || $0.version == id }
    }

    private func unsent(_ id: String) -> Int? {
        tiles.firstIndex { $0.id == id && $0.state != .sent && $0.queue.picture }
    }
}
