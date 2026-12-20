import Foundation
import XCTest
@testable import SayUncheese

func fixture(_ file: String) throws -> Data {
    let bundle = Bundle(for: APIClientTests.self)
    let url = try XCTUnwrap(bundle.url(forResource: file, withExtension: nil, subdirectory: "Fixtures"))
    return try Data(contentsOf: url)
}

func events() throws -> [WorkshopEvent] {
    try fixture("events.ndjson").split(separator: 10).map {
        try JSONDecoder().decode(WorkshopEvent.self, from: $0)
    }
}

func testEvent(_ seq: Int, _ name: String, _ data: [String: String]) throws -> Data {
    try JSONSerialization.data(withJSONObject: [
        "seq": seq, "name": name, "time": Date().ISO8601Format(), "data": data
    ])
}

private final class RequestLog: @unchecked Sendable {
    private let lock = NSLock()
    private var entries = [String]()
    func mark(_ name: String) { lock.withLock { entries.append(name) } }
    func record(_ request: URLRequest) {
        lock.withLock { entries.append((request.httpMethod ?? "") + " " + (request.url?.path ?? "")) }
    }
    func take() -> [String] {
        lock.withLock {
            defer { entries.removeAll() }
            return entries
        }
    }
}

private final class Stub: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    static let requests = RequestLog()
    static let disconnect = Notification.Name("dropAfterTen")
    private var reply: DispatchWorkItem?
    override func stopLoading() {
        reply?.cancel()
        reply = nil
        NotificationCenter.default.removeObserver(self)
    }

    @objc private func drop(_ notification: Notification) {
        NotificationCenter.default.removeObserver(self)
        client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
    }

    override func startLoading() {
        do {
            let url = try XCTUnwrap(request.url)
            var code = 200
            let body: Data
            if let state = url.host?.split(separator: ".").first, ["done", "failed", "ready"].contains(state) {
                Self.requests.record(request)
                switch url.lastPathComponent {
                case "receipt":
                    var result = try XCTUnwrap(JSONSerialization.jsonObject(
                        with: fixture("receipt-done.json")) as? [String: Any])
                    result["state"] = String(state)
                    body = try JSONSerialization.data(withJSONObject: result)
                case "takeback":
                    body = try fixture("takeback.json")
                case "events":
                    XCTAssertEqual(url.query, "after=39&wait=20")
                    body = try testEvent(40, "receipt.ready", ["status": "complete"])
                default: throw URLError(.badURL)
                }
                let response = try XCTUnwrap(HTTPURLResponse(url: url, statusCode: 200,
                                                            httpVersion: nil, headerFields: nil))
                if url.host?.contains(".slow.") == true, url.lastPathComponent == "takeback" {
                    let pending = DispatchWorkItem { [weak self] in
                        guard let self else { return }
                        Self.requests.mark("reply")
                        if state == "failed" {
                            client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                            return
                        }
                        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
                        client?.urlProtocol(self, didLoad: body)
                        client?.urlProtocolDidFinishLoading(self)
                    }
                    reply = pending
                    DispatchQueue.global().asyncAfter(deadline: .now() + 0.3, execute: pending)
                    return
                }
                client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: body)
                client?.urlProtocolDidFinishLoading(self)
                return
            }
            switch url.lastPathComponent {
            case "workshops":
                XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
                XCTAssertEqual(request.httpMethod, "POST")
                code = 201
                body = try fixture("create.json")
            case "events":
                let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems
                let after = try XCTUnwrap(query?.first { $0.name == "after" }?.value)
                if url.host == "lost.invalid" {
                    Self.requests.mark(url.query ?? "")
                    if url.query == "after=29&wait=0" {
                        body = try testEvent(30, "regrant.refused", ["helper": "helper-1"])
                    } else if url.query == "after=30&wait=0" {
                        body = try testEvent(31, "card.rebuilt", ["card": "c9", "replaces": "c2"])
                            + Data([10]) + testEvent(32, "receipt.ready", ["status": "complete"])
                    } else {
                        body = Data()
                    }
                    break
                }
                XCTAssertEqual(query?.first { $0.name == "wait" }?.value, after == "31" ? "0" : "20")
                let lines = try fixture("events.ndjson").split(separator: 10)
                switch after {
                case "0":
                    NotificationCenter.default.addObserver(
                        self, selector: #selector(drop), name: Self.disconnect, object: nil
                    )
                    body = Data(lines.prefix(10).joined(separator: [10])) + Data([10]) + lines[10].prefix(8)
                case "37":
                    Self.requests.record(request)
                    body = Data("{".utf8)
                case "10":
                    // Include the boundary twice and an extra event beyond receipt.ready.
                    let extra = #"{"seq":40,"name":"future","data":{}}"#
                    body = Data(lines.dropFirst(9).joined(separator: [10])) + Data([10]) + Data(extra.utf8)
                case "29", "31":
                    let stream = try [
                        testEvent(30, "download.not_cut", ["helper": "helper-1"]),
                        testEvent(31, "receipt.ready", ["status": "incomplete"]),
                        testEvent(32, "policy.loaded", ["helper": "helper-2"]),
                        testEvent(33, "download.cut", ["helper": "helper-2"]),
                        testEvent(34, "receipt.ready", ["status": "complete"])
                    ]
                    body = Data(stream.dropFirst(after == "29" ? 0 : 2).joined(separator: [10]))
                case "14", "15", "33":
                    var stream = lines
                    for (index, field) in [(15, "recipient"), (33, "replaces")] {
                        var row = try XCTUnwrap(JSONSerialization.jsonObject(with: lines[index]) as? [String: Any])
                        var data = try XCTUnwrap(row["data"] as? [String: String])
                        XCTAssertNotNil(data.removeValue(forKey: field))
                        row["data"] = data
                        stream[index] = try JSONSerialization.data(withJSONObject: row)
                    }
                    let cursor = try XCTUnwrap(Int(after))
                    body = Data(stream.dropFirst(cursor).joined(separator: [10]))
                default:
                    throw URLError(.badURL)
                }
            case "approve":
                XCTAssertEqual(request.httpMethod, "POST")
                let stream = try XCTUnwrap(request.httpBodyStream)
                stream.open()
                defer { stream.close() }
                let fields = try JSONSerialization.jsonObject(with: stream) as? [String: String]
                XCTAssertEqual(fields, ["request": "draft"])
                body = try fixture("approve.json")
            case "picture":
                XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "image/png")
                body = try fixture("picture.json")
            case "takeback":
                if url.host == "lost.invalid" {
                    Self.requests.mark("lost")
                    throw URLError(.networkConnectionLost)
                }
                code = 409
                body = try fixture("error-409.json")
            case "receipt" where url.host == "lost.invalid":
                Self.requests.mark("receipt")
                body = Data(#"{"state":"failed"}"#.utf8)
            default:
                throw URLError(.badURL)
            }
            if url.lastPathComponent != "workshops" {
                let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
                XCTAssertTrue(url.path.hasPrefix("/v1/workshops/\(workshop.workshop_id)/"))
                XCTAssertTrue(request.value(forHTTPHeaderField: "Authorization") == "Bearer \(workshop.token)")
            }
            let response = try XCTUnwrap(HTTPURLResponse(url: url, statusCode: code,
                                                        httpVersion: nil, headerFields: nil))
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: body)
            if url.query?.contains("after=0") != true {
                client?.urlProtocolDidFinishLoading(self)
            }
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }
}

final class APIClientTests: XCTestCase {
    func testFixtures() throws {
        func read<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
            try JSONDecoder().decode(type, from: fixture(name + ".json"))
        }
        XCTAssertFalse(try read(Workshop.self, "create").token.isEmpty)
        XCTAssertTrue(try read(Approval.self, "approve").approved)
        XCTAssertFalse(try read(Picture.self, "picture").asset_id.isEmpty)
        XCTAssertTrue(try read(Health.self, "health").ok)
        XCTAssertEqual(try read(Status.self, "status").workshops_open, 1)
        XCTAssertEqual(try read(Numbers.self, "numbers").cards_made, 6)
        XCTAssertEqual(try read(Takeback.self, "takeback").revision, 2)
        XCTAssertEqual(try read(APIError.self, "error-409").error, "wrong_state")
        XCTAssertNil(try read(Receipt.self, "receipt-ready").N)
        let done = try read(Receipt.self, "receipt-done")
        XCTAssertEqual(done.N, 5)
        XCTAssertEqual(done.rows?.count, 5)
        XCTAssertEqual(done.S_rows?.first?.version_id, 1)
        XCTAssertEqual(done.cards?.count, 13)
        let decoded = try events()
        let names = try fixture("events.ndjson").split(separator: 10).map {
            try XCTUnwrap((JSONSerialization.jsonObject(with: $0) as? [String: Any])?["name"] as? String)
        }
        XCTAssertEqual(decoded.map(\.name), names)
        for event in decoded {
            if case .unknown = event.data { XCTFail(event.name) }
            let encoded = try JSONEncoder().encode(event)
            XCTAssertEqual(try JSONDecoder().decode(WorkshopEvent.self, from: encoded), event)
        }
    }

    func testUnknownEvent() throws {
        let line = #"{"seq":1,"time":"\#(Date().ISO8601Format())","name":"future","data":{"extra":[0]}}"#
        let event = try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8))
        XCTAssertEqual(event.data, .unknown("future"))
    }

    private func client(_ host: String = "say-uncheese") -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Stub.self]
        return APIClient(baseURL: URL(string: "https://\(host).invalid")!,
                         session: URLSession(configuration: config))
    }

    func testRequestsAndConflict() async throws {
        let api = client()
        let workshop = try await api.create()
        _ = try await api.picture(Data(), in: workshop)
        let approval = try await api.approve("draft", in: workshop)
        XCTAssertTrue(approval.approved)
        do {
            _ = try await api.takeback(workshop)
            XCTFail("Expected a conflict")
        } catch let error as APIError {
            XCTAssertEqual(error.status, 409)
            XCTAssertEqual(error.error, "wrong_state")
        }
    }

    @MainActor
    func testLostRetryChecksTheBacklogAfterTheRoomStops() async throws {
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let stream = EventStream(api: client("lost"), workshop: workshop)
        defer { _ = Stub.requests.take() }
        var wall = WallState()
        for event in try events().prefix(29) { wall.apply(event) }
        _ = try await stream.load(.receipt, after: wall.lastSeq) { wall.apply($0) }
        XCTAssertEqual(wall.receiptStatus, "complete")
        XCTAssertEqual(wall.stamps(for: wall.tiles[1]), [.refused, .rebuilt])
        let calls = Stub.requests.take()
        XCTAssertEqual(calls.filter { !$0.hasSuffix("wait=20") }.prefix(5),
                       ["receipt", "lost", "receipt", "after=29&wait=0", "after=30&wait=0"])
    }

    @MainActor
    func testLostRetryWithNoEventsNeedsAFreshEmptyPoll() async throws {
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let stream = EventStream(api: client("lost"), workshop: workshop)
        defer { _ = Stub.requests.take() }
        do {
            _ = try await stream.load(.card, after: 32) { _ in XCTFail() }
            XCTFail()
        } catch EventStream.Failure.stuck {}
        XCTAssertEqual(Stub.requests.take().filter { !$0.hasSuffix("wait=20") },
                       ["receipt", "lost", "receipt", "after=32&wait=0"])
    }

    @MainActor
    func testReceiptEventWinsOverALatePostFailure() async throws {
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let stream = EventStream(api: client("failed.slow"), workshop: workshop)
        defer { _ = Stub.requests.take() }
        var received = false
        let receipt = try await stream.load(.receipt, after: 39) { event in
            if case .receipt = event.data { received = true }
        }
        XCTAssertTrue(received)
        XCTAssertEqual(receipt.takeback, "complete")
    }

    @MainActor
    func testRetryReadsEventsWhileThePostIsRunning() async throws {
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let stream = EventStream(api: client("ready.slow"), workshop: workshop)
        _ = try await stream.load(.card, after: 39) { _ in Stub.requests.mark("event") }
        let calls = Stub.requests.take()
        XCTAssertTrue(calls.contains("event"))
        XCTAssertFalse(calls.contains("reply"))
    }

    @MainActor
    func testCardAndReceiptRetriesReadFirstAndResumeDuringPost() async throws {
        let workshop = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let path = "/v1/workshops/\(workshop.workshop_id)"
        for source in [EventStream.Action.card, .receipt, .recover] {
            for state in ["ready", "failed", "done"] {
                let stream = EventStream(api: client(state), workshop: workshop)
                var sequences = [Int]()
                let result = try await stream.load(source, after: 39) { sequences.append($0.seq) }
                let post = source != .recover && state != "done"
                var expected = ["GET \(path)/receipt"]
                if post { expected += ["POST \(path)/takeback", "GET \(path)/events", "GET \(path)/receipt"] }
                let calls = Stub.requests.take()
                XCTAssertEqual(calls.first, expected.first)
                XCTAssertEqual(calls.last, expected.last)
                XCTAssertEqual(calls.sorted(), expected.sorted())
                XCTAssertEqual(sequences, post ? [40] : [])
                XCTAssertEqual(result.state, state)
                XCTAssertEqual(ReceiptSummary(result).headline, Words.common.takenBack)
            }
        }
    }

    @MainActor
    func testBrokenStreamStopsAfterThreeReconnectsAtTrustedCursor() async throws {
        let api = client()
        let workshop = try await api.create()
        do {
            try await EventStream(api: api, workshop: workshop).follow(after: 37) { _ in
                XCTFail("An unreadable line must not advance")
            }
            XCTFail("Expected a broken stream")
        } catch is DecodingError {}
        let path = "GET /v1/workshops/\(workshop.workshop_id)/events"
        XCTAssertEqual(Stub.requests.take(), Array(repeating: path, count: 4))
    }

    @MainActor
    func testReplayReadsBeyondTheFirstReceipt() async throws {
        let api = client()
        let workshop = try await api.create()
        var wall = WallState()
        for item in try events().prefix(29) { wall.apply(item) }
        try await EventStream(api: api, workshop: workshop).follow(after: wall.lastSeq) { wall.apply($0) }
        XCTAssertEqual(wall.facts, ["helper-2": [.policy, .cut]])
        XCTAssertEqual(wall.receiptStatus, "complete")
    }

    @MainActor
    func testFollowSkipsBadPayloadsAndReachesReceipt() async throws {
        let api = client()
        let workshop = try await api.create()
        var wall = WallState()
        for item in try events().prefix(14) { wall.apply(item) }
        var skipped = [String]()
        try await EventStream(api: api, workshop: workshop).follow(after: wall.lastSeq) { event in
            if case .unknown(let name) = event.data { skipped.append(name) }
            wall.apply(event)
        }
        XCTAssertEqual(skipped, ["card.released", "card.rebuilt"])
        XCTAssertEqual(wall.tiles[0].state, .made)
        XCTAssertEqual(wall.tiles[1].state, .made)
        XCTAssertEqual(wall.tiles[2].version, "c10")
        XCTAssertEqual(wall.tiles[2].state, .rebuilt)
        XCTAssertEqual(wall.receiptStatus, "complete")
    }

    @MainActor
    func testResumeAfterDrop() async throws {
        let api = client()
        let workshop = try await api.create()
        var received = [WorkshopEvent]()
        try await EventStream(api: api, workshop: workshop).follow(after: 0) { event in
            received.append(event)
            if event.seq == 10 { NotificationCenter.default.post(name: Stub.disconnect, object: nil) }
        }
        XCTAssertEqual(received.map(\.seq), Array(1...39))
        XCTAssertEqual(received, try events())
    }
}
