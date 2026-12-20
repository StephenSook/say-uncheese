import SwiftUI
import UIKit

struct HoldButton: View {
    private enum Control { case hold, confirm }
    private enum Input: Equatable { case touch, key(KeyEquivalent) }

    let confirm: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.scenePhase) private var phase
    @Environment(\.isEnabled) private var enabled
    @ViewState private var hold = HoldState()
    @ViewState private var input: Input?
    @ViewState private var start: ContinuousClock.Instant?
    @ViewState private var offered: ContinuousClock.Instant?
    @ViewState private var bounds = CGRect.zero
    @GestureState private var touching = false
    @FocusState private var focus: Control?
    @AccessibilityFocusState private var voice: Control?

    init(asking: Bool = false, confirm: @escaping () -> Void) {
        self.confirm = confirm
        _hold = ViewState(initialValue: asking ? .asking : .idle)
        _offered = ViewState(initialValue: asking ? .now : nil)
    }

    var body: some View {
        VStack {
            TimelineView(.animation(paused: hold != .holding)) { _ in
                let progress = HoldState.ring(elapsed(start), reduced: reduced)
                HoldFace(progress: progress)
            }
            .background(GeometryReader { box in
                Color.clear.onChange(of: box.size, initial: true) { _, size in
                    bounds = CGRect(origin: .zero, size: size)
                }
            })
            .contentShape(Rectangle())
            .gesture(DragGesture(minimumDistance: 0)
                .updating($touching) { _, value, _ in value = true }
                .onChanged { drag in
                    if input == nil { begin(.touch) }
                    if input == .touch && !bounds.contains(drag.location) { cancelPress() }
                }
                .onEnded { drag in
                    if bounds.contains(drag.location) { end(.touch) }
                    else if input == .touch { reset() }
                })
            .onChange(of: touching) { _, down in if !down && input == .touch { reset() } }
            .focusable().focused($focus, equals: .hold)
            .onKeyPress(keys: [.space, .return], phases: [.down, .up, .repeat]) { key in
                if key.phase == .down { begin(.key(key.key)) }
                if key.phase == .up { end(.key(key.key)) }
                return .handled
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Words.hold.guide)
            .accessibilityAddTraits(.isButton)
            .accessibilityFocused($voice, equals: .hold)
            .accessibilityAction { offer() }
            if hold == .asking {
                Button(Words.hold.confirm) {
                    guard enabled, phase == .active, offered != nil,
                          HoldState.canAccept(after: elapsed(offered)) else { dismiss(); return }
                    returnFocus()
                    offered = nil
                    hold.accept(haptic: tap, confirm: confirm)
                }
                .focused($focus, equals: .confirm)
                .accessibilityFocused($voice, equals: .confirm)
                .onAppear { focus = .confirm; voice = .confirm }
            }
        }
        .onKeyPress(.escape) { dismiss(); return .handled }
        .accessibilityAction(.escape) { dismiss() }
        .task(id: start) {
            guard let start else { return }
            let deadline = start + .seconds(Tokens.Duration.holdConfirm)
            do { try await Task.sleep(until: deadline, clock: .continuous) } catch { return }
            guard enabled, phase == .active, self.start == start, !Task.isCancelled else { return }
            hold.advance(elapsed: elapsed(start), haptic: tap, confirm: confirm)
        }
        .task(id: offered) {
            guard let offered else { return }
            let expiry = offered + .seconds(WebTiming.confirmWindow)
            do { try await Task.sleep(until: expiry, clock: .continuous) } catch { return }
            if self.offered == offered && !Task.isCancelled { dismiss() }
        }
        .onChange(of: focus) { old, _ in if old == .hold && hold == .holding { reset() } }
        .onChange(of: phase) { _, new in if new != .active { reset() } }
        .onChange(of: enabled) { _, new in if !new { reset() } }
        .onDisappear { reset() }
    }

    private func elapsed(_ instant: ContinuousClock.Instant?) -> Double {
        guard let instant else { return 0 }
        let time = instant.duration(to: .now).components
        return Double(time.seconds) + Double(time.attoseconds) / 1e18
    }

    private func begin(_ source: Input) {
        guard enabled, phase == .active, input == nil else { return }
        offered = nil
        input = source
        start = .now
        hold.begin()
    }

    private func end(_ source: Input) {
        guard input == source else { return }
        let quick = hold == .holding && HoldState.offersConfirm(after: elapsed(start))
        reset()
        if quick && source == .touch { offer() }
    }

    private func offer() {
        guard enabled, phase == .active, input == nil else { return }
        hold.ask()
        offered = .now
    }

    private func returnFocus() {
        if focus == .confirm { focus = .hold }
        if voice == .confirm { voice = .hold }
    }

    private func dismiss() { returnFocus(); reset() }
    private func cancelPress() { start = nil; hold.cancel() }
    private func reset() { input = nil; offered = nil; cancelPress() }
    private func tap() { UIImpactFeedbackGenerator(style: .medium).impactOccurred() }
}

struct HoldFace: View {
    let progress: Double

    var body: some View {
        Text(Words.hold.guide)
            .font(.custom("ProtestRiot-Regular", size: 22, relativeTo: .headline))
            .foregroundStyle(Ink.paperEggnog)
            .padding(.horizontal, 24).padding(.vertical, 15)
            .paper(Ink.inkChimney)
            .background(RoundedRectangle(cornerRadius: 16).fill(Ink.redHolly).offset(y: 4))
            .overlay {
                RoundedRectangle(cornerRadius: 11).trim(from: 0, to: progress)
                    .stroke(Ink.goldTinsel, lineWidth: 4).padding(4)
            }
    }
}
