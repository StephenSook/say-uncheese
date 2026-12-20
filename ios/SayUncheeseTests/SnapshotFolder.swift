import SwiftUI
import UIKit
import XCTest
@testable import SayUncheese

@MainActor
struct SnapshotFolder {
    private let directory: URL

    init(_ raw: String) throws {
        let repo = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().resolvingSymlinksInPath()
        let requested = URL(fileURLWithPath: raw, isDirectory: true).standardizedFileURL
        // Resolve even when the leaf folder does not exist yet.
        var parent = requested
        while !FileManager.default.fileExists(atPath: parent.path) {
            guard parent.path != "/" else { throw CocoaError(.fileNoSuchFile) }
            parent.deleteLastPathComponent()
        }
        guard raw.hasPrefix("/"),
              !parent.resolvingSymlinksInPath().pathComponents.starts(with: repo.pathComponents)
        else { throw CocoaError(.fileWriteNoPermission) }
        try FileManager.default.createDirectory(at: requested, withIntermediateDirectories: true)
        directory = requested.resolvingSymlinksInPath()
        guard !directory.pathComponents.starts(with: repo.pathComponents) else {
            throw CocoaError(.fileWriteNoPermission)
        }
    }

    func save(_ name: String, _ screen: some View) async throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let size = scene.screen.bounds.size
        let content = screen
            .font(.script).foregroundStyle(Ink.inkChimney).buttonStyle(SnowButton())
            .tint(Ink.inkChimney)
            .frame(width: size.width, height: size.height)
            .background(Ink.paperEggnog)
            .transaction { $0.disablesAnimations = true }
        let host = UIHostingController(rootView: content)
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(origin: .zero, size: size)
        window.rootViewController = host
        window.isHidden = false
        defer { window.isHidden = true; window.rootViewController = nil }
        window.layoutIfNeeded()
        host.view.layoutIfNeeded()
        // Give state tasks time to finish before capturing the settled screen.
        if name != "loader" {
            try await Task.sleep(for: .seconds(Tokens.Duration.stickerOn))
        }
        let format = UIGraphicsImageRendererFormat()
        format.scale = scene.screen.scale
        let png = UIGraphicsImageRenderer(size: size, format: format).pngData { _ in
            XCTAssertTrue(window.drawHierarchy(in: window.bounds, afterScreenUpdates: true))
        }
        let url = directory.appendingPathComponent(name + ".png")
        try png.write(to: url, options: .atomic)
        let saved = try XCTUnwrap(UIImage(contentsOfFile: url.path)?.cgImage)
        XCTAssertEqual(saved.width, Int(size.width * format.scale))
        XCTAssertEqual(saved.height, Int(size.height * format.scale))
    }
}
