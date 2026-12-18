import SwiftUI
import UIKit

struct HoldButton: View {
    let confirm: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.scenePhase) private var phase
    @ViewState private var hold = HoldState()
    @ViewState private var alert = false
    @GestureState private var touching = false

    var body: some View {
        HStack {
            ZStack {
                Circle().stroke(Ink.paperEggnog, lineWidth: 3)
                Circle().trim(from: 0, to: touching ? 1 : 0)
                    .stroke(Ink.goldTinsel, lineWidth: 5)
                    .rotationEffect(.degrees(-90))
                    .animation(reduced || !touching ? nil : .linear(duration: Tokens.Duration.holdConfirm),
                               value: touching)
                Image(systemName: "hand.raised.fill")
            }
            .frame(width: 38, height: 38)
            Text(Words.hold.label).font(.script.bold())
        }
        .padding(16)
        .frame(minWidth: 44, minHeight: 44)
        .foregroundStyle(Ink.paperEggnog)
        .paper(Ink.inkChimney)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 0)
            .updating($touching) { _, active, _ in active = true }
            .onEnded { _ in hold.cancel() })
        .task(id: touching) {
            guard touching else {
                if hold == .holding { hold.cancel() }
                return
            }
            hold.begin()
            let duration = Tokens.Duration.holdConfirm
            do { try await Task.sleep(for: .seconds(duration)) } catch { return }
            guard !Task.isCancelled, touching, phase == .active else { return }
            hold.advance(elapsed: duration, haptic: tap, confirm: confirm)
        }
        .onChange(of: phase) { _, new in if new != .active { hold.cancel() } }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Words.hold.label)
        .accessibilityAddTraits(.isButton)
        .accessibilityAction {
            hold.ask()
            alert = true
        }
        .alert(Words.hold.label, isPresented: $alert) {
            Button(Words.hold.confirm) { hold.accept(haptic: tap, confirm: confirm) }
            Button("Cancel", role: .cancel) { hold.cancel() }
        }
    }

    private func tap() {
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
    }
}
