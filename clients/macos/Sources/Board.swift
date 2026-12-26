// Groot's board: the glass sheet at the side of the screen that it draws on, with your
// day, the notebook, its tools and what it did in tabs beside the drawings. It comes
// in when Groot has something to show and stays until you put it away (⌥⇧W, Esc or
// its close button), so what Groot says out loud and what you look at can differ.
// Like the panel it never activates the helper: the app you were in stays in front.
// What is on it is in BoardModel.swift, its look in BoardView.swift.

import AppKit
import Combine
import SwiftUI

private final class BoardPanel: NSPanel {
    var onCancel: () -> Void = {}

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    override func cancelOperation(_ sender: Any?) { onCancel() }
}

@MainActor
final class Board: NSObject, NSWindowDelegate {
    let model: BoardModel
    private let link = BoardLink()
    private let seedling: SeedlingModel
    private var settling: AnyCancellable?
    /// Out of the way while Groot does something on this Mac.
    private var isAside = false
    private var returns = false

    /// Whether it comes in by itself when Groot draws: kept on this Mac only.
    static let opensKey = "boardOpensItself"
    private static let frameKey = "boardFrame"
    private nonisolated static let defaults = NSSize(width: 480, height: 640)
    private static let smallest = NSSize(width: 380, height: 300)
    private nonisolated static let margin: CGFloat = 14
    private static let slide: CGFloat = 36

    /// `todos` is the panel's own list, so both show the same.
    init(seedling: SeedlingModel, todos: TodoModel) {
        self.seedling = seedling
        model = BoardModel(todos: todos)
        super.init()
        UserDefaults.standard.register(defaults: [Self.opensKey: true])
        link.receive = { [weak self] contents in self?.model.receive(contents) }
        model.drew = { [weak self] in
            if UserDefaults.standard.bool(forKey: Self.opensKey) { self?.show() }
        }
        model.emptied = { [weak self] in
            if self?.model.section == .board { self?.hide() }
        }
        settling = seedling.$state.dropFirst().removeDuplicates().filter { $0 == .idle }
            .sink { [weak self] _ in self?.model.catchUp() }
    }

    private lazy var window: BoardPanel = {
        let window = BoardPanel(
            contentRect: NSRect(origin: .zero, size: Self.defaults),
            styleMask: [.borderless, .nonactivatingPanel, .fullSizeContentView, .resizable],
            backing: .buffered, defer: true)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        window.level = .floating
        window.hidesOnDeactivate = false
        window.isReleasedWhenClosed = false
        window.minSize = Self.smallest
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        window.delegate = self
        window.onCancel = { [weak self] in self?.hide() }

        let surface = NSVisualEffectView()
        surface.material = .popover
        surface.blendingMode = .behindWindow
        surface.state = .active
        surface.maskImage = Panel.roundedMask(radius: Metrics.panelRadius)
        let content = NSHostingView(
            rootView: BoardView(model: model, seedling: seedling, close: { [weak self] in self?.hide() })
                .followsTextSize())
        content.sizingOptions = []
        content.frame = surface.bounds
        content.autoresizingMask = [.width, .height]
        surface.addSubview(content)
        window.contentView = surface
        return window
    }()

    func start() { link.start() }
    func stop() { link.stop() }

    /// ⌥⇧W: there, or not.
    func toggle() {
        if window.isVisible { hide() } else { show() }
    }

    /// Shows one place on it, for something else that leads there.
    func show(at place: BoardPlace) {
        model.turn(to: place)
        show()
    }

    func show() {
        guard !isAside else {
            returns = true
            return
        }
        guard !window.isVisible else { return }
        let frame = Self.place(remembered)
        let still = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        window.alphaValue = 0
        window.setFrame(still ? frame : frame.offsetBy(dx: Self.slide, dy: 0), display: true)
        window.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.28
            context.timingFunction = CAMediaTimingFunction(name: .easeOut)
            window.animator().alphaValue = 1
            window.animator().setFrame(frame, display: true)
        }
        model.appear(true)
    }

    func hide() {
        returns = false
        guard window.isVisible else { return }
        window.orderOut(nil)
        model.appear(false)
    }

    /// A step on the Mac is about to run: its clicks must land on the app below.
    func stepAside() {
        guard !isAside else { return }
        let wasVisible = window.isVisible
        hide()
        isAside = true
        returns = wasVisible
    }

    /// The task on the Mac is over.
    func comeBack() {
        guard isAside else { return }
        isAside = false
        if returns { show() }
    }

    // MARK: Its place

    func windowDidEndLiveResize(_ notification: Notification) { remember() }
    func windowDidMove(_ notification: Notification) {
        // Only when you drag it: coming in moves it too.
        if NSEvent.pressedMouseButtons != 0 { remember() }
    }

    private func remember() {
        UserDefaults.standard.set(NSStringFromRect(window.frame), forKey: Self.frameKey)
    }

    private var remembered: NSRect? {
        UserDefaults.standard.string(forKey: Self.frameKey).map(NSRectFromString)
    }

    private static func place(_ remembered: NSRect?) -> NSRect {
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        return place(remembered, in: screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900))
    }

    /// Where you left it if that is on the screen in use; otherwise at its right edge,
    /// as large as you left it.
    nonisolated static func place(_ remembered: NSRect?, in screen: NSRect) -> NSRect {
        if let remembered, screen.contains(remembered) { return remembered }
        let most = screen.insetBy(dx: margin, dy: margin)
        let height = remembered?.height ?? max(defaults.height, screen.height * 0.74)
        let size = NSSize(width: min(remembered?.width ?? defaults.width, most.width), height: min(height, most.height))
        return NSRect(x: most.maxX - size.width, y: most.maxY - size.height, width: size.width, height: size.height)
    }
}
