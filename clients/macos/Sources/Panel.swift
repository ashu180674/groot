// The Groot panel: the one surface everything Groot says or asks appears in (what it
// draws, and what there is to look through, is on the board, Board.swift). A typed
// question and its answer, a write to review, a step to confirm and the to-dos are
// modes of it, never windows of their own. It drops in at the top of the screen the
// pointer is on, like Spotlight, and it never activates the helper: the app you were
// in stays in front, so a fill or a step on your Mac still lands there. Its look is
// in PanelViews.swift and Theme.swift.

import AppKit
import SwiftUI

/// What the panel is showing.
enum PanelMode {
    /// The field, waiting for a typed question.
    case ask
    /// The question, sent; the seedling turns its leaves until the answer comes.
    case thinking(String)
    case answer(Answer)
    /// A typed question failed: why, under the field so it can be asked again.
    case problem(String)
    /// A write waiting for the user, shown in full.
    case review(Proposal)
    /// What became of a reviewed write, or why it couldn't be done.
    case result(title: String, text: String, failed: Bool)
    /// A step on this Mac that needs a yes (Confirm.swift); `spoken` when it
    /// can also be said, which a task in the background doesn't listen for.
    case confirm(String, spoken: Bool)
    /// A step that goes ahead at the deadline unless the user stops it (Confirm.swift).
    case countdown(String, until: Date)
    case todos

    /// The question field sits in the header: asking, and what follows a question.
    var hasField: Bool {
        switch self {
        case .ask, .thinking, .answer, .problem: true
        default: false
        }
    }

    /// Clicking elsewhere closes it, as it closes Spotlight. A confirmation
    /// waits for its answer, and a question in flight for its own.
    var closesOnBlur: Bool {
        switch self {
        case .confirm, .countdown, .thinking: false
        default: true
        }
    }

    var isThinking: Bool {
        if case .thinking = self { return true }
        return false
    }
}

/// A typed question's answer, and what came with it.
struct Answer {
    let question: String
    let text: String
    /// How a fill went, unless it simply worked.
    let note: String?
    /// Writes the answer proposed, waiting for the user.
    let waiting: [Proposal]
}

/// What the user can do from the panel. The helper (App.swift) decides what
/// each one means; the panel only reports it.
@MainActor
struct PanelActions {
    var ask: (_ question: String, _ includeWindow: Bool) -> Void = { _, _ in }
    var review: (Proposal) -> Void = { _ in }
    var decide: (_ proposal: Proposal, _ run: Bool) -> Void = { _, _ in }
    var close: () -> Void = {}
}

@MainActor
final class PanelModel: ObservableObject {
    @Published var mode = PanelMode.ask
    @Published var draft = ""
    @Published var includeWindow = false
    /// The app whose window a typed question can include; nil when there is none.
    @Published var frontApp: String?
    /// Bumped to put the cursor in the field.
    @Published var focusRequest = 0
    let seedling: SeedlingModel
    let todos = TodoModel()
    var actions = PanelActions()
    /// Answers the confirmation on screen (Confirm.swift).
    var confirm: (Bool) -> Void = { _ in }

    init(seedling: SeedlingModel) {
        self.seedling = seedling
    }

    /// Esc: the same as answering no, stopping, or closing, by mode.
    func cancel() {
        switch mode {
        case .confirm, .countdown: confirm(false)
        case .thinking: break  // Groot's own Esc hotkey stops the answer
        default: actions.close()
        }
    }
}

/// The panel's window: borderless, floating, and able to take the keyboard
/// without bringing the helper to the front.
private final class PanelWindow: NSPanel {
    /// Where the top edge stays while the content grows and shrinks.
    var anchor: NSPoint?
    var onCancel: () -> Void = {}

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    override func cancelOperation(_ sender: Any?) { onCancel() }

    /// Every resize keeps the panel centred under its anchor, growing down.
    override func setFrame(_ frameRect: NSRect, display flag: Bool) {
        var frame = frameRect
        if let anchor {
            frame.origin = NSPoint(x: (anchor.x - frame.width / 2).rounded(), y: anchor.y - frame.height)
        }
        super.setFrame(frame, display: flag)
        invalidateShadow()
    }
}

@MainActor
final class Panel: NSObject, NSWindowDelegate {
    let model: PanelModel

    private lazy var window: PanelWindow = {
        let window = PanelWindow(
            contentRect: NSRect(x: 0, y: 0, width: Metrics.panelWidth, height: Metrics.headerHeight),
            styleMask: [.borderless, .nonactivatingPanel, .fullSizeContentView], backing: .buffered, defer: true)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.level = .floating
        window.hidesOnDeactivate = false
        window.isReleasedWhenClosed = false
        window.becomesKeyOnlyIfNeeded = false
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        window.delegate = self
        window.onCancel = { [weak self] in self?.model.cancel() }

        let surface = NSVisualEffectView()
        surface.material = .popover
        surface.blendingMode = .behindWindow
        surface.state = .active
        surface.maskImage = Self.roundedMask(radius: Metrics.panelRadius)
        let content = NSHostingView(rootView: PanelView(model: model).followsTextSize())
        content.sizingOptions = [.minSize, .maxSize]
        content.translatesAutoresizingMaskIntoConstraints = false
        surface.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: surface.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: surface.trailingAnchor),
            content.topAnchor.constraint(equalTo: surface.topAnchor),
            content.bottomAnchor.constraint(equalTo: surface.bottomAnchor),
        ])
        window.contentView = surface
        return window
    }()

    init(model: PanelModel) {
        self.model = model
    }

    var isVisible: Bool { window.isVisible }

    /// The user is typing in it, or it waits for them: nothing else may take its place.
    var isInUse: Bool {
        guard window.isVisible else { return false }
        switch model.mode {
        case .thinking, .problem, .result: return window.isKeyWindow
        case .answer(let answer): return !answer.waiting.isEmpty || window.isKeyWindow
        default: return true
        }
    }

    /// What came while the panel was in use, oldest first.
    private var later: [() -> Void] = []

    /// Runs `show` now, or once the user is done with what the panel shows. For what
    /// arrives by itself, such as how work in the background ended.
    func whenFree(_ show: @escaping () -> Void) {
        if isInUse { later.append(show) } else { show() }
    }

    /// Shows `mode`, dropping the panel in if it was away. `focus` gives it the
    /// keyboard (still without bringing the helper to the front).
    func show(_ mode: PanelMode, focus: Bool = true) {
        model.mode = mode
        fadeLater(mode)
        if !window.isVisible {
            place()
            window.orderFrontRegardless()
        }
        if focus {
            window.makeKey()
            if mode.hasField { model.focusRequest += 1 }
        }
    }

    /// Bumped by every show and hide, so only the latest message fades.
    private var shown = 0

    /// How long a message stays: long enough to read, then out of the way.
    /// Longer when nothing is said aloud: reading is then the only way to get it.
    static func readingTime(_ text: String, spoken: Bool = VoiceOutput.isOn) -> TimeInterval {
        min(spoken ? 12 : 40, max(4, 2 + Double(text.count) * (spoken ? 0.05 : 0.07)))
    }

    /// Answers and outcomes leave by themselves after a few seconds; anything
    /// that waits for the user (a field, a review, a confirmation) stays.
    private func fadeLater(_ mode: PanelMode) {
        shown += 1
        let text: String
        switch mode {
        case .answer(let answer) where answer.waiting.isEmpty: text = answer.text + (answer.note ?? "")
        case .result(_, let body, _): text = body
        case .problem(let message): text = message
        default: return
        }
        schedule(shown, after: Self.readingTime(text))
    }

    private func schedule(_ generation: Int, after delay: TimeInterval) {
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            guard let self, self.shown == generation, self.window.isVisible else { return }
            // Being read, clicked or typed in (a question asked again): wait.
            if NSMouseInRect(NSEvent.mouseLocation, self.window.frame, false) || self.window.isKeyWindow {
                self.schedule(generation, after: 1.5)
                return
            }
            self.hide()
        }
    }

    func hide() {
        shown += 1
        window.orderOut(nil)
        // After whoever hid it has shown what comes next, if anything.
        DispatchQueue.main.async { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.window.isVisible, !self.later.isEmpty else { return }
                self.later.removeFirst()()
            }
        }
    }

    /// Stays on screen but hands the keyboard back to the app in front, so a
    /// fill or a typed step goes there and not into the panel.
    func releaseFocus() {
        guard window.isKeyWindow else { return }
        window.orderOut(nil)
        window.orderFrontRegardless()
    }

    /// A step on the Mac is about to run: a waiting question gets out of the
    /// way so the step's clicks land on the app, not on the panel.
    func stepAside() {
        if model.mode.isThinking { window.orderOut(nil) }
    }

    /// Shows a step to confirm; `answer` hears the click.
    func confirm(_ what: String, spoken: Bool = true, answer: @escaping (Bool) -> Void) {
        model.confirm = answer
        show(.confirm(what, spoken: spoken), focus: false)
    }

    /// Whether the card asking about `what` for a task in the background is on screen.
    func isConfirming(_ what: String) -> Bool {
        guard window.isVisible, case .confirm(what, spoken: false) = model.mode else { return false }
        return true
    }

    /// Shows a step that runs at `deadline` unless stopped; `answer` hears the click.
    func countdown(_ what: String, until deadline: Date, answer: @escaping (Bool) -> Void) {
        model.confirm = answer
        show(.countdown(what, until: deadline), focus: false)
    }

    /// The confirmation was answered, by click, voice or its deadline.
    func endConfirm() {
        model.confirm = { _ in }
        switch model.mode {
        case .confirm, .countdown: hide()
        default: break
        }
    }

    func windowDidResignKey(_ notification: Notification) {
        if model.mode.closesOnBlur { hide() }
    }

    /// A fifth of the way down the screen the pointer is on, centred.
    private func place() {
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        guard let visible = screen?.visibleFrame else { return }
        window.anchor = NSPoint(x: visible.midX, y: visible.maxY - visible.height * 0.18)
        window.setFrame(window.frame, display: false)
    }

    static func roundedMask(radius: CGFloat) -> NSImage {
        let side = radius * 2 + 1
        let image = NSImage(size: NSSize(width: side, height: side), flipped: false) { rect in
            NSColor.black.setFill()
            NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius).fill()
            return true
        }
        image.capInsets = NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius)
        image.resizingMode = .stretch
        return image
    }
}
