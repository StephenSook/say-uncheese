import Foundation

struct APIClient: Sendable {
    let baseURL: URL
    let session: URLSession
    var onExpiry: (@MainActor @Sendable () -> Void)?

    init(baseURL: URL, session: URLSession = URLSession(configuration: .ephemeral)) {
        self.baseURL = baseURL
        self.session = session
    }

    func create() async throws -> Workshop {
        try await json(post(URLRequest(url: baseURL.appending(path: "v1/workshops"))))
    }

    func picture(_ png: Data, in workshop: Workshop) async throws -> Picture {
        try await json(post(request("picture", workshop), png, type: "image/png"))
    }

    func grant(_ workshop: Workshop) async throws {
        _ = try await send(post(request("grant", workshop)))
    }

    func approve(_ id: String, in workshop: Workshop) async throws -> Approval {
        let body = try JSONEncoder().encode(["request": id])
        return try await json(post(request("approve", workshop), body))
    }

    func takeback(_ workshop: Workshop) async throws -> Takeback {
        try await json(post(request("takeback", workshop)))
    }

    func receipt(_ workshop: Workshop) async throws -> Receipt {
        try await json(request("receipt", workshop))
    }

    func card(_ id: String, in workshop: Workshop) async throws -> Data {
        try await send(request("cards/" + id, workshop))
    }

    func health() async throws -> Health { try await json(URLRequest(url: baseURL.appending(path: "health"))) }
    func status() async throws -> Status { try await json(URLRequest(url: baseURL.appending(path: "status.json"))) }
    func numbers() async throws -> Numbers { try await json(URLRequest(url: baseURL.appending(path: "numbers.json"))) }

    func events(_ workshop: Workshop, after: Int, wait: Int = 20) async throws -> URLSession.AsyncBytes {
        var call = request("events", workshop)
        call.url?.append(queryItems: [
            URLQueryItem(name: "after", value: String(after)), URLQueryItem(name: "wait", value: String(wait))
        ])
        let (bytes, response) = try await session.bytes(for: call)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        if !(200..<300).contains(http.statusCode) {
            if http.statusCode == 401 || http.statusCode == 403 {
                bytes.task.cancel()
                throw await failure(http.statusCode, Data())
            }
            var body = Data()
            for try await byte in bytes.prefix(8192) { body.append(byte) }
            throw await failure(http.statusCode, body)
        }
        return bytes
    }

    func request(_ path: String, _ workshop: Workshop) -> URLRequest {
        let url = baseURL.appending(path: "v1/workshops").appending(component: workshop.workshop_id)
        var request = URLRequest(url: url.appending(path: path), cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue("Bearer " + workshop.token, forHTTPHeaderField: "Authorization")
        return request
    }

    func post(_ request: URLRequest, _ body: Data = Data("{}".utf8),
              type: String = "application/json") -> URLRequest {
        var call = request
        call.httpMethod = "POST"
        call.httpBody = body
        call.setValue(type, forHTTPHeaderField: "Content-Type")
        return call
    }

    private func failure(_ status: Int, _ body: Data) async -> APIError {
        if status == 401 || status == 403 { await onExpiry?() }
        var error = (try? JSONDecoder().decode(APIError.self, from: body))
            ?? APIError(error: "response", fix: nil)
        error.status = status
        return error
    }

    func send(_ request: URLRequest, delegate: URLSessionTaskDelegate? = nil) async throws -> Data {
        let (body, response) = try await session.data(for: request, delegate: delegate)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        guard (200..<300).contains(http.statusCode) else { throw await failure(http.statusCode, body) }
        return body
    }

    private func json<T: Decodable>(_ request: URLRequest) async throws -> T {
        try await JSONDecoder().decode(T.self, from: send(request))
    }
}
