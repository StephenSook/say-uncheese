import XCTest
@testable import SayUncheese

// Only one script runs at a time. URLSession calls the protocol off the main actor.
private final class Script: @unchecked Sendable {
    private let lock = NSLock()
    private var replies = [(Int, Data)]()
    private var requests = [String]()
    private var queries = [String]()
    private var uploads = [String: Data]()
    private var event: Data?

    func client(_ responses: [(Int, Data)], event: Data? = nil) -> APIClient {
        lock.withLock {
            self.event = event
            replies = responses
            requests = []
            queries = []
            uploads = [:]
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WorkshopStub.self]
        return APIClient(baseURL: URL(string: "https://workshop.invalid")!,
                         session: URLSession(configuration: config))
    }

    var calls: [String] { lock.withLock { requests } }
    var eventQueries: [String] { lock.withLock { queries } }
    var pictures: [String: Data] { lock.withLock { uploads } }

    func next(_ request: URLRequest) throws -> (Int, Data) {
        try lock.withLock {
            let url = try XCTUnwrap(request.url)
            requests.append(url.lastPathComponent)
            if url.lastPathComponent == "events" { queries.append(url.query ?? "") }
            if url.lastPathComponent == "events", let event {
                self.event = nil
                return (200, event)
            }
            if url.lastPathComponent == "picture" {
                let stream = try XCTUnwrap(request.httpBodyStream)
                stream.open()
                defer { stream.close() }
                var bytes = [UInt8](repeating: 0, count: 4)
                let count = stream.read(&bytes, maxLength: bytes.count)
                XCTAssertEqual(count, 3)
                uploads[url.deletingLastPathComponent().lastPathComponent] = Data(bytes.prefix(max(0, count)))
            }
            guard !replies.isEmpty else { throw URLError(.badServerResponse) }
            return replies.removeFirst()
        }
    }
}

private final class WorkshopStub: URLProtocol, @unchecked Sendable {
    static let script = Script()
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        do {
            let (status, data) = try Self.script.next(request)
            let response = try XCTUnwrap(HTTPURLResponse(url: XCTUnwrap(request.url), statusCode: status,
                                                        httpVersion: nil, headerFields: ["Content-Type": "application/json"]))
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            if request.url?.lastPathComponent == "events", status == 401 || status == 403, data.isEmpty {
                // A short, untyped prefix can stay buffered until the connection breaks.
                client?.urlProtocol(self, didLoad: Data(repeating: 32, count: 4096))
                DispatchQueue.global().asyncAfter(deadline: .now() + 0.3) { [weak self] in
                    guard let self else { return }
                    client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                }
                return
            }
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }
}

@MainActor
final class WorkshopTests: XCTestCase {
    private let script = WorkshopStub.script
    private let busy = (503, Data(#"{"error":"busy","fix":"wait"}"#.utf8))

    func testOwnerBacklogAfterFailedGrantKeepsRetry() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let backlog = try [
            testEvent(1, "owner.started", [:]),
            testEvent(2, "owner.telegram", ["state": "channel_busy"]),
            testEvent(3, "owner.future", [:])
        ]
        let api = script.client([
            busy, (200, Data(#"{"state":"picture"}"#.utf8)),
            (200, Data(backlog.joined(separator: [10]))), (200, Data()), (200, Data())
        ])
        do {
            try await api.grant(room)
            XCTFail("Expected grant to fail")
        } catch let error as APIError {
            XCTAssertEqual(error.status, 503)
        }
        let receipt = try await api.receipt(room)
        XCTAssertEqual(receipt.state, "picture")
        var wall = WallState()
        try await EventStream(api: api, workshop: room).follow(after: 0, backlogOnly: true) { event in
            wall.apply(event)
            XCTAssertFalse(wall.hasVisitEvent, event.name)
        }
        XCTAssertEqual(wall.lastSeq, backlog.count)
        try await api.grant(room)
        XCTAssertEqual(script.calls, ["grant", "receipt", "events", "events", "grant"])
    }

    func testBrokenWallRetryResumesAtTheNextApprovalWithoutPosting() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let log = try events()
        let cursor = try XCTUnwrap(log.firstIndex { $0.name == "access.requested" })
        let lines = try fixture("events.ndjson").split(separator: 10)
        for state in ["granting", "ready", "failed"] {
            var wall = WallState()
            for item in log.prefix(cursor) { wall.apply(item) }
            let api = try script.client([
                (409, Data()), (200, JSONEncoder().encode(["state": state])),
                (200, Data(lines.dropFirst(cursor).joined(separator: [10]))), (200, fixture("receipt-done.json"))
            ])
            let stream = EventStream(api: api, workshop: room)
            do {
                _ = try await stream.load(.follow, after: wall.lastSeq) { _ in XCTFail() }
                XCTFail("Expected a broken stream")
            } catch EventStream.Failure.broken {
                wall.failure = .broken
            }
            XCTAssertTrue(wall.beginRequest())
            var sawPrompt = false
            let result = try await stream.load(.recover, after: wall.lastSeq, onResume: {
                wall.sending = false
            }) { event in
                wall.apply(event)
                if case .requested(let request) = event.data {
                    sawPrompt = wall.requests.contains(request)
                    XCTAssertFalse(wall.busy)
                    XCTAssertNil(wall.failure)
                    XCTAssertNil(wall.revision)
                }
            }
            XCTAssertTrue(sawPrompt)
            XCTAssertEqual(result.state, "done")
            XCTAssertEqual(script.calls, ["events", "receipt", "events", "receipt"])
            XCTAssertEqual(script.eventQueries, Array(repeating: "after=\(cursor)&wait=20", count: 2))
        }
    }

    func testRecoveryFollowsARunningTakebackWithoutPosting() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        var wall = WallState()
        let log = try events()
        for item in log.dropLast() { wall.apply(item) }
        let api = try script.client([
            (200, Data(#"{"state":"taking_back"}"#.utf8)),
            (200, JSONEncoder().encode(XCTUnwrap(log.last))), (200, fixture("receipt-done.json"))
        ])
        let stream = EventStream(api: api, workshop: room)
        let result = try await stream.load(.recover, after: wall.lastSeq, onResume: {
            XCTFail("The hold must stay disabled during take-back")
        }) { wall.apply($0) }
        XCTAssertEqual(wall.receiptStatus, "complete")
        XCTAssertEqual(result.state, "done")
        XCTAssertEqual(script.calls, ["receipt", "events", "receipt"])
    }

    func testRecoveryKeepsAReceiptAlreadySeenInTheStream() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let api = try script.client([(200, fixture("receipt-ready.json"))])
        let stream = EventStream(api: api, workshop: room)
        var wall = WallState()
        for item in try events() { wall.apply(item) }
        _ = try await stream.load(.recover, after: wall.lastSeq, receiptSeen: wall.receiptStatus != nil) { _ in
            XCTFail("The receipt has already arrived")
        }
        XCTAssertEqual(script.calls, ["receipt"])
    }

    func testRecoveryStopsAtAnExpiredRoom() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        for code in [401, 403] {
            var api = script.client([(code, Data())])
            var expired = false
            api.onExpiry = { expired = true }
            do {
                _ = try await EventStream(api: api, workshop: room).load(.recover, after: 0) { _ in XCTFail() }
                XCTFail("Expected an expired session")
            } catch EventStream.Failure.expired {}
            XCTAssertTrue(expired)
            XCTAssertEqual(script.calls, ["receipt"])
        }
    }

    func testExpiryStopsTheStreamEvenWhenTheErrorBodyIsLost() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        for code in [401, 403] {
            var api = script.client([(code, Data()), (code, Data("{}".utf8))])
            var expired = false
            api.onExpiry = { expired = true }
            do {
                _ = try await EventStream(api: api, workshop: room).load(.follow, after: 0) { _ in XCTFail() }
                XCTFail()
            } catch EventStream.Failure.expired {}
            XCTAssertTrue(expired)
            XCTAssertEqual(script.calls, ["events"])
        }
    }

    func testExpiryReachesTheVisitEvenWhenAViewHandlesTheError() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        var api = script.client([(409, Data()), (401, Data()), (403, Data())])
        var expirations = 0
        api.onExpiry = { expirations += 1 }
        _ = try? await api.approve("draft", in: room)
        XCTAssertEqual(expirations, 0)
        _ = try? await api.card("c1", in: room)
        XCTAssertEqual(expirations, 1)
        _ = try? await api.approve("draft", in: room)
        XCTAssertEqual(expirations, 2)
    }

    func testNoHelpersOpensAnEmptyReceipt() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let check = WorkshopCheckIn(room, foreground: true, receiptVisible: false)
        let waiting = script.client([(200, Data(#"{"state":"failed"}"#.utf8)), (403, Data())])
        var failed = false
        var expired = false
        await check.run(api: waiting, sleep: { _ in
            if self.script.calls.count >= 2 { throw CancellationError() }
        }, expire: { expired = true }, update: { failed = $0 == "failed" })
        XCTAssertTrue(failed)
        XCTAssertTrue(expired)
        XCTAssertEqual(script.calls, ["receipt", "receipt"])
        let result = #"""
        {"state":"failed","takeback":"no_helpers","N":0,"K":0,"F":0,"pending":0,"unverified":0,"cards":[]}
        """#
        let commit = try JSONSerialization.data(withJSONObject: [
            "seq": 1, "time": Date().ISO8601Format(), "name": "takeback.committed", "data": ["revision": 2]
        ])
        let ready = try testEvent(2, "receipt.ready", ["status": "no_helpers"])
        let api = script.client([(200, Data(result.utf8))], event: commit + Data([10]) + ready)
        var wall = WallState()
        let receipt = try await EventStream(api: api, workshop: room).load(.follow, after: 0) { wall.apply($0) }
        XCTAssertEqual(wall.receiptStatus, "no_helpers")
        XCTAssertTrue(wall.tiles.isEmpty)
        let summary = ReceiptSummary(receipt)
        XCTAssertTrue(summary.cards.isEmpty)
        XCTAssertEqual(summary.guide, Words.receipt.guide)
        XCTAssertEqual(summary.headline, Words.common.takenBack)
        XCTAssertEqual(script.calls, ["events", "receipt"])
    }

    func testSettleWaitsForTheRoomAndStopsOnExpiry() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let running = (200, Data(#"{"state":"taking_back"}"#.utf8))
        for state in ["ready", "failed"] {
            let last = try JSONEncoder().encode(["state": state])
            let api = script.client([running, (500, Data()), (200, last)])
            var waits = [Duration]()
            let result = try await EventStream(api: api, workshop: room).settle { interval in
                waits.append(interval)
                if waits.count > 2 { throw CancellationError() }
            }
            XCTAssertEqual(result.state, state)
            XCTAssertEqual(waits, [.seconds(2), .seconds(2)])
            XCTAssertEqual(script.calls, ["receipt", "receipt", "receipt"])
        }
        for code in [401, 403] {
            let api = script.client([(code, Data())])
            do {
                _ = try await EventStream(api: api, workshop: room).settle { _ in
                    XCTFail()
                    throw CancellationError()
                }
                XCTFail()
            } catch EventStream.Failure.expired {}
            XCTAssertEqual(script.calls, ["receipt"])
        }
    }

    func testCheckInOnlyWhileForegroundWithAnOpenWorkshopAndNoReceipt() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let api = try script.client([busy, (200, fixture("receipt-ready.json")), (401, Data())])
        for inactive in [
            WorkshopCheckIn(room, foreground: false, receiptVisible: false),
            WorkshopCheckIn(nil, foreground: true, receiptVisible: false),
            WorkshopCheckIn(room, foreground: true, receiptVisible: true)
        ] {
            XCTAssertNil(inactive.id)
            await inactive.run(api: api) { _ in XCTFail(); throw CancellationError() }
        }
        XCTAssertTrue(script.calls.isEmpty)

        let active = WorkshopCheckIn(room, foreground: true, receiptVisible: false)
        XCTAssertEqual(active.id, room.workshop_id)
        let start = ContinuousClock.now
        var ticks = 0
        await active.run(api: api, start: start) { deadline in
            XCTAssertEqual(self.script.calls.count, ticks)
            ticks += 1
            guard ticks <= 3 else { XCTFail(); throw CancellationError() }
            XCTAssertEqual(start.duration(to: deadline), .seconds(ticks * 45))
        }
        XCTAssertEqual(script.calls, ["receipt", "receipt", "receipt"])
    }

    func testCancelledCheckInDoesNotReadAfterWaking() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let api = script.client([])
        let active = WorkshopCheckIn(room, foreground: true, receiptVisible: false)
        await Task {
            await active.run(api: api) { _ in
                withUnsafeCurrentTask { $0?.cancel() }
            }
        }.value
        XCTAssertTrue(script.calls.isEmpty)
    }

    func testHoldAfterBusyCanWithdrawTheFirstQueuedCardWhileGranting() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let api = try script.client([
            busy, (200, Data(#"{"state":"granting"}"#.utf8)), (200, fixture("takeback.json")),
            (200, fixture("receipt-done.json"))
        ], event: testEvent(3, "receipt.ready", ["status": "complete"]))
        do {
            _ = try await api.takeback(room)
            XCTFail()
        } catch let error as APIError {
            XCTAssertEqual(error.status, 503)
        }

        var wall = WallState()
        for event in try events().prefix(2) { wall.apply(event) }
        XCTAssertEqual(wall.tiles.map(\.state), [.queued])
        var hold = HoldState()
        hold.begin()
        var action: EventStream.Action?
        hold.advance(elapsed: Tokens.Duration.holdConfirm, haptic: {}, confirm: { action = .hold })
        let stream = EventStream(api: api, workshop: room)
        let result = try await stream.load(XCTUnwrap(action), after: wall.lastSeq) { wall.apply($0) }
        XCTAssertEqual(script.calls.prefix(2), ["takeback", "receipt"])
        XCTAssertEqual(script.calls.dropFirst(2).dropLast().sorted(), ["events", "takeback"])
        XCTAssertEqual(script.calls.last, "receipt")
        XCTAssertEqual(wall.receiptStatus, "complete")
        XCTAssertEqual(result.state, "done")
    }

    func testDoneEndsCheckIns() async throws {
        let room = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let api = try script.client([(200, fixture("receipt-done.json"))])
        let active = WorkshopCheckIn(room, foreground: true, receiptVisible: false)
        await active.run(api: api) { _ in
            guard self.script.calls.isEmpty else { XCTFail(); throw CancellationError() }
        }
        XCTAssertEqual(script.calls, ["receipt"])
    }

    func testWallGetsTheWorkshopBeforeGrantCanFail() async throws {
        let api = try script.client([
            (201, fixture("create.json")), (200, fixture("picture.json")), (500, Data()),
            (200, Data(#"{"state":"failed"}"#.utf8))
        ])
        let room = try await api.startDrawing(Data([1, 2, 3]), notice: { _ in }, announce: { _ in })
        XCTAssertEqual(script.calls, ["workshops", "picture"])
        do {
            try await api.grant(room)
            XCTFail()
        } catch let error as APIError {
            XCTAssertEqual(error.status, 500)
        }
        let check = WorkshopCheckIn(room, foreground: true, receiptVisible: false)
        var failed = false
        await check.run(api: api, sleep: { _ in
            if self.script.calls.last == "receipt" { throw CancellationError() }
        }, update: { failed = $0 == "failed" })
        XCTAssertTrue(failed)
    }

    func testBusyOnlyRetriesCreationAndAnnouncesOnce() async throws {
        let api = try script.client([
            busy, (503, Data(#"{"error":"busy","fix":"closing"}"#.utf8)),
            (201, fixture("create.json")), (200, fixture("picture.json")), (200, Data())
        ])
        var elapsed = Duration.zero
        var notices = [String?]()
        var speech = [String]()
        let room = try await api.startDrawing(Data([1, 2, 3]), sleep: { interval in
            elapsed += interval
            XCTAssertEqual(elapsed, .seconds(10 * self.script.calls.count))
            XCTAssertEqual(notices.count, self.script.calls.count)
        }, notice: { notices.append($0) }, announce: { speech.append($0) })
        try await api.grant(room)
        XCTAssertEqual(elapsed, .seconds(20))
        XCTAssertEqual(notices, [Words.draw.busy + "\nwait", Words.draw.busy + "\nclosing", nil])
        XCTAssertEqual(speech, [Words.draw.busy])
        XCTAssertEqual(Array(script.pictures.values), [Data([1, 2, 3])])
        XCTAssertEqual(script.calls, ["workshops", "workshops", "workshops", "picture", "grant"])
    }

    func testBusyWithoutAnEstimateShowsOneNotice() async throws {
        let replies = try [nil, "", Words.draw.busy, "The workshop is busy. Please try again."].map {
            (503, try JSONEncoder().encode(APIError(error: "busy", fix: $0)))
        }
        let api = try script.client(replies + [
            (201, fixture("create.json")), (200, fixture("picture.json")), (200, Data())
        ])
        var notices = [String?]()
        _ = try await api.startDrawing(Data([1, 2, 3]), sleep: { _ in },
                                       notice: { notices.append($0) }, announce: { _ in })
        XCTAssertEqual(notices, replies.map { _ in Words.draw.busy } + [nil])
    }

    func testEachDrawingOpensItsOwnWorkshop() async throws {
        let first = try JSONDecoder().decode(Workshop.self, from: fixture("create.json"))
        let second = Workshop(workshop_id: UUID().uuidString, token: UUID().uuidString)
        let api = try script.client([first, second].flatMap { room in
            [(201, try JSONEncoder().encode(room)), (200, try fixture("picture.json")), (200, Data())]
        })
        let drawings = [Data([1, 2, 3]), Data([4, 5, 6])]
        for png in drawings {
            let room = try await api.startDrawing(png, sleep: { _ in XCTFail() },
                                                  notice: { _ in XCTFail() }, announce: { _ in XCTFail() })
            try await api.grant(room)
        }
        XCTAssertEqual(script.calls, ["workshops", "picture", "grant", "workshops", "picture", "grant"])
        XCTAssertEqual(script.pictures, [first.workshop_id: drawings[0], second.workshop_id: drawings[1]])
    }

    func testCancellationStopsBusyRetry() async throws {
        let api = script.client([busy])
        let submission = Task {
            try await api.startDrawing(Data(), sleep: { _ in
                withUnsafeCurrentTask { $0?.cancel() }
            }, notice: { _ in }, announce: { _ in })
        }
        do {
            _ = try await submission.value
            XCTFail()
        } catch is CancellationError {}
        XCTAssertEqual(script.calls, ["workshops"])
    }

    func testOtherErrorsAndBusyUploadDoNotRetry() async throws {
        let created = (201, try fixture("create.json"))
        for replies in [[(409, busy.1)], [(503, Data(#"{"error":"other"}"#.utf8))], [created, busy]] {
            let api = script.client(replies)
            do {
                _ = try await api.startDrawing(Data([1, 2, 3]), sleep: { _ in XCTFail() },
                                               notice: { _ in XCTFail() }, announce: { _ in XCTFail() })
                XCTFail()
            } catch let error as APIError {
                XCTAssertEqual(error.status, replies.last?.0)
            }
            XCTAssertEqual(script.calls.count, replies.count)
        }
    }
}
