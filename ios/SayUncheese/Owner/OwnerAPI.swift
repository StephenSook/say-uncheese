import Foundation

// A redirect can change the path even when it keeps the host.
final class OwnerRedirectGuard: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest) async -> URLRequest? { nil }
}

extension APIClient {
    func createOwner(origin: URL, token: String) async throws -> Workshop {
        guard baseURL == origin, origin.scheme == "https", origin.host != nil,
              origin.user == nil, origin.password == nil, origin.query == nil, origin.fragment == nil,
              origin.path.isEmpty || origin.path == "/" else { throw URLError(.badURL) }
        let url = origin.appending(path: "v1/owner/workshops")
        var call = post(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
        call.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        let data = try await send(call, delegate: OwnerRedirectGuard())
        let room = try JSONDecoder().decode(Workshop.self, from: data)
        guard !room.token.isEmpty, room.token != token,
              room.workshop_id.wholeMatch(of: #/[A-Za-z0-9_-]{16,64}/#) != nil
        else { throw URLError(.badServerResponse) }
        return room
    }

    enum PhotoResult { case accepted, refused }

    // Either reply can arrive first. A lost reply must not cause a second upload.
    func uploadPhoto(_ jpeg: Data, in room: Workshop) async throws -> PhotoResult {
        try await withThrowingTaskGroup(of: PhotoResult?.self) { group in
            defer { group.cancelAll() }
            group.addTask {
                let call = post(request("photo", room), jpeg, type: "image/jpeg")
                do {
                    let data = try await send(call, delegate: OwnerRedirectGuard())
                    _ = try JSONDecoder().decode(Picture.self, from: data)
                    return .accepted
                } catch let error as APIError {
                    guard error.status == 409, error.error == "owner_gate" else { throw error }
                    return .refused
                } catch {
                    return nil
                }
            }
            group.addTask { try? await photoEvent(in: room) }
            for try await result in group {
                if let result { return result }
            }
            throw URLError(.badServerResponse)
        }
    }

    private func photoEvent(in room: Workshop) async throws -> PhotoResult? {
        let bytes = try await events(room, after: 0)
        defer { bytes.task.cancel() }
        for try await line in bytes.lines {
            let event = try JSONDecoder().decode(WorkshopEvent.self, from: Data(line.utf8))
            switch event.data {
            case .ownerPhotoRefused: return .refused
            case .ownerPhotoAccepted: return .accepted
            default: continue
            }
        }
        return nil
    }
}
