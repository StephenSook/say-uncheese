import Foundation
import ImageIO
import PhotosUI
import UniformTypeIdentifiers

enum OwnerPhoto {
    static var pickerConfiguration: PHPickerConfiguration {
        var config = PHPickerConfiguration()
        config.filter = .images
        config.selectionLimit = 1
        return config
    }

    @MainActor
    static func load(_ provider: NSItemProvider) async throws -> Data {
        try await withCheckedThrowingContinuation { continuation in
            provider.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                guard let data else {
                    continuation.resume(throwing: URLError(.cannotDecodeContentData))
                    return
                }
                continuation.resume(with: Result { try jpeg(data) })
            }
        }
    }

    // Apply orientation and encode only the selected pixels, without the source metadata.
    static func jpeg(_ data: Data) throws -> Data {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 1024
        ]
        let output = NSMutableData()
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              CGImageSourceGetCount(source) == 1,
              let pixels = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              let destination = CGImageDestinationCreateWithData(output, UTType.jpeg.identifier as CFString, 1, nil)
        else { throw URLError(.cannotDecodeContentData) }
        CGImageDestinationAddImage(destination, pixels, nil)
        guard CGImageDestinationFinalize(destination), output.length <= 8 * 1024 * 1024
        else { throw URLError(.dataLengthExceedsMaximum) }
        return output as Data
    }
}
