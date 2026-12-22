import ImageIO
import os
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

private final class OwnerCreationStub: URLProtocol, @unchecked Sendable {
    static let state = OSAllocatedUnfairLock(initialState: (redirect: Int?.none, requests: [URLRequest]()))

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let redirect = Self.state.withLock { state in
            state.requests.append(request)
            return state.redirect
        }
        guard let url = request.url else { return XCTFail() }
        if url.path == "/v1/owner/workshops", let code = redirect {
            let target = URL(string: "/redirected", relativeTo: url)!.absoluteURL
            let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: "HTTP/1.1",
                                           headerFields: ["Location": target.absoluteString])!
            var next = request
            next.url = target
            if code == 302 {
                next.httpMethod = "GET"
                next.httpBody = nil
            }
            // A plain didReceive would bypass URLSession's redirect delegate.
            client?.urlProtocol(self, wasRedirectedTo: next, redirectResponse: response)
            // Finish the original response if the delegate declines the redirect.
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocolDidFinishLoading(self)
            return
        }

        // A followed redirect or a missed origin check would otherwise succeed.
        let response = HTTPURLResponse(url: url, statusCode: 201, httpVersion: nil, headerFields: nil)!
        let body = #"{"workshop_id":"\#(OwnerStub.room)","token":"visit"}"#
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

private func ownerItem(_ origin: URL) -> [String: Any] {
    [kSecClass as String: kSecClassGenericPassword,
     kSecAttrService as String: "app.sayuncheese.ios.owner",
     kSecAttrAccount as String: origin.absoluteString,
     kSecAttrSynchronizable as String: kSecAttrSynchronizableAny]
}

@MainActor
final class OwnerCreationTests: XCTestCase {
    func testOwnerKeychainOverwritesOneDeviceOnlyItemAndRemovesItTwice() throws {
        let origin = try XCTUnwrap(URL(string: "https://\(UUID().uuidString).invalid"))
        let store = OwnerKeychain(origin: origin)
        addTeardownBlock {
            let status = SecItemDelete(ownerItem(origin) as CFDictionary)
            XCTAssertTrue(status == errSecSuccess || status == errSecItemNotFound)
        }

        XCTAssertTrue(store.save("first"))
        XCTAssertEqual(store.read(), "first")
        XCTAssertTrue(store.save("second"))
        XCTAssertEqual(store.read(), "second")

        var lookup = ownerItem(origin)
        lookup[kSecReturnAttributes as String] = true
        lookup[kSecMatchLimit as String] = kSecMatchLimitAll
        var result: CFTypeRef?
        XCTAssertEqual(SecItemCopyMatching(lookup as CFDictionary, &result), errSecSuccess)
        let items = try XCTUnwrap(result as? [[String: Any]])
        XCTAssertEqual(items.count, 1)
        let item = try XCTUnwrap(items.first)
        XCTAssertEqual(item[kSecAttrAccessible as String] as? String,
                       kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String)
        XCTAssertEqual(item[kSecAttrSynchronizable as String] as? Bool, false)

        XCTAssertTrue(store.remove())
        XCTAssertNil(store.read())
        XCTAssertEqual(SecItemCopyMatching(ownerItem(origin) as CFDictionary, nil), errSecItemNotFound)
        XCTAssertTrue(store.remove())
    }

    private func client(_ baseURL: URL, redirect: Int? = nil) -> APIClient {
        OwnerCreationStub.state.withLock { $0 = (redirect, []) }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 2
        config.protocolClasses = [OwnerCreationStub.self]
        return APIClient(baseURL: baseURL, session: URLSession(configuration: config))
    }

    func testCreateOwnerRejectsInvalidOrMismatchedOriginsBeforeSending() async throws {
        let valid = try XCTUnwrap(URL(string: "https://owner.invalid"))
        for value in ["http://owner.invalid", "https://owner.invalid?query=1",
                      "https://user@owner.invalid", "https://owner.invalid/path",
                      "https://other.invalid"] {
            let origin = try XCTUnwrap(URL(string: value))
            // Only the last case should fail the equality check.
            let api = client(origin.host == "other.invalid" ? valid : origin)
            defer { api.session.invalidateAndCancel() }
            do {
                _ = try await api.createOwner(origin: origin, token: OwnerStub.key)
                XCTFail("Accepted \(value)")
            } catch {
                XCTAssertEqual((error as? URLError)?.code, .badURL, value)
            }
            XCTAssertEqual(OwnerCreationStub.state.withLock { $0.requests.count }, 0, value)
        }
    }

    func testCreateOwnerRefusesSameOriginRedirectsWithoutResendingAuthorization() async throws {
        let origin = try XCTUnwrap(URL(string: "https://owner.invalid"))
        for code in [307, 302] {
            let api = client(origin, redirect: code)
            defer { api.session.invalidateAndCancel() }
            do {
                _ = try await api.createOwner(origin: origin, token: OwnerStub.key)
                XCTFail("Followed \(code)")
            } catch {
                XCTAssertEqual((error as? APIError)?.status, code)
            }
            let requests = OwnerCreationStub.state.withLock { $0.requests }
            XCTAssertEqual(requests.count, 1, "Redirect \(code)")
            let first = try XCTUnwrap(requests.first)
            XCTAssertEqual(first.httpMethod, "POST")
            XCTAssertEqual(first.url, origin.appending(path: "v1/owner/workshops"))
            XCTAssertTrue(first.value(forHTTPHeaderField: "Authorization") == "Bearer " + OwnerStub.key)
            for next in requests.dropFirst() {
                XCTAssertTrue(next.value(forHTTPHeaderField: "Authorization") == nil, "Forwarded Authorization")
            }
        }
    }
}
