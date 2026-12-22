import PhotosUI
import SwiftUI

struct OwnerKeyView: View {
    @ObservedObject var flow: OwnerFlow
    @Environment(\.dismiss) private var dismiss
    @ViewState private var failed = false

    var body: some View {
        PillScroll(title: Words.native.accessKey) {
            VStack(spacing: 20) {
                // Only the system paste control sees the clipboard. Never render its contents.
                PasteButton(payloadType: String.self) { values in
                    if values.count == 1, let key = values.first, flow.paste(key) { dismiss() }
                    else { failed = true }
                }
                if flow.available {
                    Button(Words.native.removeKey) {
                        if flow.remove() { dismiss() } else { failed = true }
                    }
                }
                if failed { Text(Words.native.keyFailed) }
                Button(Words.native.close) { dismiss() }
                    .buttonStyle(SnowButton(fill: Ink.cardSnow))
            }
            .padding(20)
        }
    }
}

struct OwnerView: View {
    @ObservedObject var flow: OwnerFlow
    let api: APIClient
    let draw: () -> Void
    let accepted: (Workshop, Data) -> Void
    @ViewState private var selection: NSItemProvider?

    var body: some View {
        ZStack {
            switch flow.stage {
            case .idle:
                EmptyView()
            case .picker:
                OwnerPicker { provider in
                    if let provider { selection = provider }
                    else { flow.cancel() }
                }
            case .sending:
                PillScroll(title: Words.draw.making) { ProgressView() }
            case .consent, .refused, .failed:
                PillScroll(title: Words.native.usePhoto) {
                    VStack(spacing: 20) {
                        if let message = flow.message {
                            Text(message)
                            Button(Words.native.drawInstead, action: draw)
                        } else {
                            Text(Words.native.consent)
                            Button(Words.native.agree, action: flow.confirm)
                                .buttonStyle(SnowButton(fill: Ink.redHolly))
                        }
                        Button(Words.native.close, action: flow.cancel)
                            .buttonStyle(SnowButton(fill: Ink.cardSnow))
                    }
                    .multilineTextAlignment(.center)
                    .padding(20)
                }
            }
        }
        .interactiveDismissDisabled(flow.stage == .sending)
        .task(id: selection) {
            guard let selection else { return }
            let visit = await flow.upload(using: api) { try await OwnerPhoto.load(selection) }
            if let visit, !Task.isCancelled { accepted(visit.workshop, visit.jpeg) }
        }
    }
}

private struct OwnerPicker: UIViewControllerRepresentable {
    let selected: (NSItemProvider?) -> Void

    func makeUIViewController(context: Context) -> PHPickerViewController {
        let picker = PHPickerViewController(configuration: OwnerPhoto.pickerConfiguration)
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ picker: PHPickerViewController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(selected) }

    @MainActor
    final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let selected: (NSItemProvider?) -> Void
        init(_ selected: @escaping (NSItemProvider?) -> Void) { self.selected = selected }

        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            selected(results.first?.itemProvider)
        }
    }
}
