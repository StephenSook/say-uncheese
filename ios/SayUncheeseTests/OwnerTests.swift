import ImageIO
import PhotosUI
import Security
import XCTest
@testable import SayUncheese

private func event(_ seq: Int, _ name: String, _ data: [String: Any]) throws -> WorkshopEvent {
    let body = try JSONSerialization.data(withJSONObject: [
        "seq": seq, "time": Date().ISO8601Format(), "name": name, "data": data
    ])
    return try JSONDecoder().decode(WorkshopEvent.self, from: body)
}

@MainActor
private final class TestKeychain: OwnerTokenStore {
    var value: String?
    var reads = 0
    var writable = true

    func read() -> String? { reads += 1; return value }
    func save(_ token: String) -> Bool {
        if writable { value = token }
        return writable
    }
    func remove() -> Bool { value = nil; return true }
}

private final class OwnerStub: URLProtocol, @unchecked Sendable {
    static let key = UUID().uuidString
    static let room = "abcdefghijklmnop"
    static let jpeg = Data([255, 216, 255, 217])

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        guard let url = request.url else { return XCTFail() }
        let auth = request.value(forHTTPHeaderField: "Authorization")
        let root = "/v1/workshops/" + Self.room
        let owner = url.path == "/v1/owner/workshops"
        if owner {
            XCTAssertTrue(auth == "Bearer " + Self.key)
            XCTAssertNil(url.query)
        } else if url.path == "/v1/workshops" {
            XCTAssertNil(auth)
        } else {
            XCTAssertTrue(auth == "Bearer visit")
        }
        XCTAssertEqual(request.httpMethod, url.lastPathComponent == "events" ? "GET" : "POST")
        var code = 200
        let body: String
        switch url.path {
        case "/v1/owner/workshops", "/v1/workshops":
            if !owner { XCTAssertEqual(url.host, "route.invalid") }
            code = 201
            let id = owner ? Self.room : "visitor-workshop"
            body = #"{"workshop_id":"\#(id)","token":"visit"}"#
        case root + "/photo":
            XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "image/jpeg")
            if let stream = request.httpBodyStream {
                stream.open()
                defer { stream.close() }
                var buffer = [UInt8](repeating: 0, count: 32)
                let count = stream.read(&buffer, maxLength: buffer.count)
                XCTAssertEqual(Data(buffer.prefix(max(0, count))), Self.jpeg)
            } else {
                XCTAssertEqual(request.httpBody, Self.jpeg)
            }
            switch url.host {
            case "gate.invalid", "route.invalid":
                code = 409
                body = #"{"error":"owner_gate","fix":"The model check did not pass."}"#
            case "pending.invalid":
                // Only the event stream has the result.
                return
            case "lost.invalid":
                client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
                return
            case "state.invalid":
                code = 409
                body = #"{"error":"state"}"#
            default: body = #"{"asset_id":"photo"}"#
            }
        case root + "/events":
            XCTAssertEqual(url.query, "after=0&wait=20")
            if ["lost.invalid", "pending.invalid"].contains(url.host) {
                let rows = try! [
                    event(1, "owner.started", [:]),
                    event(2, "owner.model_check", ["passed": false, "model": "scripted", "elapsed_ms": 0]),
                    event(3, "owner.photo_refused", ["reason": "model_check"])
                ]
                body = try! rows.map { String(decoding: try JSONEncoder().encode($0), as: UTF8.self) }
                    .joined(separator: "\n") + "\n"
            } else { body = "" }
        case root + "/picture" where url.host == "route.invalid":
            code = 404
            body = #"{"error":"path"}"#
        case root + "/picture", "/v1/workshops/visitor-workshop/picture":
            XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "image/png")
            body = #"{"asset_id":"drawing"}"#
        case root + "/grant": body = "{}"
        default: XCTFail(url.path); code = 404; body = "{}"
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
final class OwnerTests: XCTestCase {
    private func api(_ host: String = "photo.invalid") -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 2
        config.protocolClasses = [OwnerStub.self]
        return APIClient(baseURL: URL(string: "https://" + host)!, session: URLSession(configuration: config))
    }

    func testKeychainAloneControlsEntry() {
        let store = TestKeychain()
        let origin = api().baseURL
        let flow = OwnerFlow(origin: origin, store: store)
        XCTAssertFalse(flow.available)
        flow.begin()
        XCTAssertEqual(flow.stage, .idle)
        store.writable = false
        XCTAssertFalse(flow.paste(OwnerStub.key))
        XCTAssertFalse(flow.available)
        store.writable = true
        XCTAssertFalse(flow.paste("bad\r\nheader"))
        XCTAssertTrue(flow.paste(OwnerStub.key))
        XCTAssertTrue(store.value == OwnerStub.key)
        XCTAssertTrue(OwnerFlow(origin: origin, store: store).available)
        XCTAssertGreaterThan(store.reads, 0)
        let defaults = UserDefaults.standard.dictionaryRepresentation()
        XCTAssertFalse(String(describing: defaults).contains(OwnerStub.key))
        XCTAssertTrue(flow.remove())
        XCTAssertNil(store.value)
        XCTAssertFalse(flow.available)
        let keychain = OwnerKeychain(origin: origin)
        XCTAssertEqual(keychain.query[kSecAttrSynchronizable as String] as? Bool, false)
        XCTAssertEqual(keychain.attributes[kSecAttrAccessible as String] as? String,
                       kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String)
        XCTAssertNotEqual(keychain.query[kSecAttrAccount as String] as? String,
                          OwnerKeychain(origin: api("other.invalid").baseURL).query[kSecAttrAccount as String] as? String)
    }

    func testConsentPrecedesPickerAndReadingAndResetsOnCancellation() async {
        let api = api()
        let flow = OwnerFlow(origin: api.baseURL, store: TestKeychain())
        XCTAssertTrue(flow.paste(OwnerStub.key))
        flow.confirm()
        XCTAssertEqual(flow.stage, .idle)
        flow.begin()
        XCTAssertEqual(flow.stage, .consent)
        _ = await flow.upload(using: api) { XCTFail(); return Data() }
        flow.confirm()
        XCTAssertEqual(flow.stage, .picker)
        flow.cancel()
        _ = await flow.upload(using: api) { XCTFail(); return Data() }
        flow.begin()
        XCTAssertEqual(flow.stage, .consent)
    }

    func testOnlyOwnerCreationUsesOwnerToken() async throws {
        let api = api()
        let store = TestKeychain()
        let flow = OwnerFlow(origin: api.baseURL, store: store)
        XCTAssertTrue(flow.paste(OwnerStub.key))
        flow.begin()
        flow.confirm()
        let result = await flow.upload(using: api) { OwnerStub.jpeg }
        let visit = try XCTUnwrap(result)
        XCTAssertEqual(visit.jpeg, OwnerStub.jpeg)
        XCTAssertTrue(visit.workshop.token == "visit")
        try await api.grant(visit.workshop)
        let other = self.api("other.invalid")
        flow.begin()
        flow.confirm()
        let wrong = await flow.upload(using: other) { XCTFail(); return Data() }
        XCTAssertNil(wrong)
    }

    func testLosingKeyWhilePickingDoesNotReadPhoto() async {
        let api = api()
        let store = TestKeychain()
        let flow = OwnerFlow(origin: api.baseURL, store: store)
        XCTAssertTrue(flow.paste(OwnerStub.key))
        flow.begin()
        flow.confirm()
        store.value = nil
        _ = await flow.upload(using: api) { XCTFail("Photo was read"); return Data() }
        XCTAssertFalse(flow.available)
        XCTAssertEqual(flow.stage, .idle)
    }

    func testGateAndRefusedEventOfferDrawingInSameWorkshop() async throws {
        for host in ["gate.invalid", "lost.invalid", "pending.invalid"] {
            let api = api(host)
            let flow = OwnerFlow(origin: api.baseURL, store: TestKeychain())
            XCTAssertTrue(flow.paste(OwnerStub.key))
            flow.begin()
            flow.confirm()
            let result = await flow.upload(using: api) { OwnerStub.jpeg }
            XCTAssertNil(result)
            XCTAssertEqual(flow.stage, .refused)
            XCTAssertEqual(flow.message, Words.native.photoRefused)
            XCTAssertEqual(flow.message?.split(separator: "\n").count, 1)
            let room = try XCTUnwrap(flow.drawInstead())
            let visit = try await api.startDrawing(Data([1]), reusing: room, notice: { _ in }, announce: { _ in })
            XCTAssertEqual(visit.workshop_id, OwnerStub.room)
            XCTAssertEqual(flow.stage, .idle)
        }
    }

    func testOtherConflictsAreNotOwnerRefusals() async {
        let api = api("state.invalid")
        let flow = OwnerFlow(origin: api.baseURL, store: TestKeychain())
        XCTAssertTrue(flow.paste(OwnerStub.key))
        flow.begin()
        flow.confirm()
        _ = await flow.upload(using: api) { OwnerStub.jpeg }
        XCTAssertEqual(flow.stage, .failed)
        XCTAssertNil(flow.drawInstead())
    }

    func testDrawingCanContinueWhenOwnerWorkshopDoesNotAllowPicture() async throws {
        let api = api("route.invalid")
        let room = Workshop(workshop_id: OwnerStub.room, token: "visit")
        var checkIns = [String?]()
        let track: (Workshop?) -> Void = { checkIns.append($0?.workshop_id) }
        let visit = try await api.startDrawing(Data([1]), reusing: room, opened: track,
                                               notice: { _ in }, announce: { _ in })
        XCTAssertEqual(checkIns, [room.workshop_id, nil, visit.workshop_id])
        XCTAssertEqual(visit.workshop_id, "visitor-workshop")
    }

    func testOwnerRedirectsAreRejectedEvenOnTheSameHost() async {
        let client = api()
        let response = HTTPURLResponse(url: client.baseURL.appending(path: "v1/owner/workshops"),
                                       statusCode: 307, httpVersion: nil, headerFields: nil)!
        let task = client.session.dataTask(with: client.baseURL)
        for url in [client.baseURL, api("other.invalid").baseURL] {
            let next = await OwnerRedirectGuard().urlSession(client.session, task: task,
                willPerformHTTPRedirection: response, newRequest: URLRequest(url: url))
            XCTAssertNil(next)
        }
    }

    func testPickerAllowsOneImageOnly() {
        let config = OwnerPhoto.pickerConfiguration
        XCTAssertEqual(config.selectionLimit, 1)
        XCTAssertEqual(config.filter, .images)
    }

    func testPhotoConversionProducesOneBoundedJPEG() throws {
        let source = try XCTUnwrap(CGContext(data: nil, width: 4500, height: 900, bitsPerComponent: 8,
            bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let bytes = NSMutableData()
        let output = try XCTUnwrap(CGImageDestinationCreateWithData(bytes, "public.png" as CFString, 1, nil))
        CGImageDestinationAddImage(output, try XCTUnwrap(source.makeImage()), nil)
        XCTAssertTrue(CGImageDestinationFinalize(output))
        let jpeg = try OwnerPhoto.jpeg(bytes as Data)
        XCTAssertLessThanOrEqual(jpeg.count, 8 * 1024 * 1024)
        let image = try XCTUnwrap(CGImageSourceCreateWithData(jpeg as CFData, nil))
        XCTAssertEqual(CGImageSourceGetType(image) as String?, "public.jpeg")
        XCTAssertEqual(CGImageSourceGetCount(image), 1)
        let picture = try XCTUnwrap(CGImageSourceCreateImageAtIndex(image, 0, nil))
        XCTAssertLessThanOrEqual(picture.width, 4096)
        XCTAssertEqual(Double(picture.width) / Double(picture.height), 5, accuracy: 0.05)
        XCTAssertThrowsError(try OwnerPhoto.jpeg(Data()))
    }

    func testOwnerEventsKeepTheirFieldsAndSequence() throws {
        let rows = try [
            event(1, "owner.started", [:]),
            event(2, "owner.model_check", ["passed": true, "model": "scripted", "elapsed_ms": 0]),
            event(3, "owner.photo_refused", ["reason": "route"]),
            event(4, "owner.photo_accepted", ["width": 43, "height": 29])
        ]
        XCTAssertEqual(rows[1].data, .ownerModelCheck(.init(passed: true, model: "scripted", elapsed_ms: 0)))
        XCTAssertEqual(rows[2].data, .ownerPhotoRefused(.init(reason: "route")))
        XCTAssertEqual(rows[3].data, .ownerPhotoAccepted(.init(width: 43, height: 29)))
        var wall = WallState()
        for row in rows {
            if case .unknown = row.data { XCTFail(row.name) }
            let bytes = try JSONEncoder().encode(row)
            XCTAssertEqual(try JSONDecoder().decode(WorkshopEvent.self, from: bytes), row)
            wall.apply(row)
        }
        XCTAssertEqual(wall.lastSeq, rows.count)
        XCTAssertFalse(wall.hasVisitEvent)
        wall.apply(try event(5, "workshop.ready", ["helpers": ["helper-1"]]))
        XCTAssertTrue(wall.hasVisitEvent)
        XCTAssertEqual(wall.helpers, ["helper-1"])
    }
}
