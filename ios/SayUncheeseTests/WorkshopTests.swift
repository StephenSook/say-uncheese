import XCTest
@testable import SayUncheese

// Only one script runs at a time. URLSession calls the protocol off the main actor.
private final class Script: @unchecked Sendable {
    private let lock = NSLock()
    private var replies = [(Int, Data)]()
    private var requests = [String]()

    func client(_ responses: [(Int, Data)]) -> APIClient {
        lock.withLock {
            replies = responses
            requests = []
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [WorkshopStub.self]
        return APIClient(baseURL: URL(string: "https://workshop.invalid")!,
                         session: URLSession(configuration: config))
    }

    var calls: [String] { lock.withLock { requests } }

    func next(_ request: URLRequest) throws -> (Int, Data) {
        try lock.withLock {
            let url = try XCTUnwrap(request.url)
            requests.append(url.lastPathComponent)
            if url.lastPathComponent == "picture" {
                let stream = try XCTUnwrap(request.httpBodyStream)
                stream.open()
                defer { stream.close() }
                var bytes = [UInt8](repeating: 0, count: 4)
                let count = stream.read(&bytes, maxLength: bytes.count)
                XCTAssertEqual(count, 3)
                XCTAssertEqual(bytes.prefix(3), [1, 2, 3])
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
                                                        httpVersion: nil, headerFields: nil))
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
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

    func testBusyOnlyRetriesCreationAndAnnouncesOnce() async throws {
        let api = try script.client([
            busy, (503, Data(#"{"error":"busy","fix":"closing"}"#.utf8)),
            (201, fixture("create.json")), (200, fixture("picture.json")), (200, Data())
        ])
        var elapsed = Duration.zero
        var notices = [String?]()
        var speech = [String]()
        _ = try await api.startDrawing(Data([1, 2, 3]), sleep: { interval in
            elapsed += interval
            XCTAssertEqual(elapsed, .seconds(10 * self.script.calls.count))
            XCTAssertEqual(notices.count, self.script.calls.count)
        }, notice: { notices.append($0) }, announce: { speech.append($0) })
        XCTAssertEqual(elapsed, .seconds(20))
        XCTAssertEqual(notices, ["wait", "closing", nil])
        XCTAssertEqual(speech, [Words.draw.busy])
        XCTAssertEqual(script.calls, ["workshops", "workshops", "workshops", "picture", "grant"])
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
