// The buddy: the seedling (Seedling.swift) by the cursor while Groot is
// working (listening, thinking, speaking, or showing an error or a stop). It
// hides when Groot is idle. Clicks pass straight through it; it never takes
// focus. On by default; ⌥⇧B turns it off or on, and the choice is remembered.
// What Groot has to tell you ("Opened Chrome.", "Stopped.", an answer) shows in
// a bubble beside it and fades after a few seconds; only what needs your yes
// goes to the centre panel.

import AppKit
import SwiftUI

/// Where the seedling is, in screen points from the top-left of the main display.
struct BuddyPlace: Equatable {
    let frame: CGRect
    /// To the left of the user's cursor, at a screen's right edge, instead of its right.
    let flipped: Bool
}

/// The bubble's words; nil when there is nothing to say.
@MainActor
final class BuddyMessage: ObservableObject {
    @Published var text: String?
    /// Left of the cursor (near the screen's right edge): the bubble goes
    /// first, so the seedling stays by the cursor.
    @Published var flipped = false
}

private struct BuddyView: View {
    @ObservedObject var model: SeedlingModel
    @ObservedObject var message: BuddyMessage
    @AppStorage(TextSize.key) private var textSize = TextSize.standard
    @AppStorage(VoiceOutput.key) private var spoken = true

    var body: some View {
        HStack(alignment: .top, spacing: 6) {
            if message.flipped {
                bubble
                seedling
            } else {
                seedling
                bubble
            }
        }
        .fixedSize()
        .padding(4)
        .id("\(textSize.rawValue) \(spoken)")
    }

    private var seedling: some View {
        SeedlingView(model: model)
            .shadow(color: .black.opacity(0.3), radius: 2, y: 1)
    }

    @ViewBuilder private var bubble: some View {
        if let text = message.text {
            // An explicit width: inside a fixed-size stack, a maximum alone
            // would lay the text out on one line and cut it off.
            Text(text)
                .font(.system(size: Buddy.fontSize(of: text)))
                .foregroundStyle(.primary)
                .lineLimit(Buddy.lines())
                .frame(width: Buddy.textWidth(text), alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(.primary.opacity(0.1)))
                .shadow(color: .black.opacity(0.2), radius: 4, y: 2)
                .padding(.top, 8)
        }
    }
}

@MainActor
final class Buddy {
    static var bubbleWidth: CGFloat { bubbleWidth() }
    static var fontSize: CGFloat { fontSize() }

    /// As wide as its larger text needs to keep the same words on a line.
    static func bubbleWidth(spoken: Bool = VoiceOutput.isOn) -> CGFloat {
        (300 * VoiceOutput.textScale(on: spoken)).rounded()
    }

    /// An emoji by itself is a picture, not a word to read.
    static func fontSize(of text: String) -> CGFloat { fontSize * (text.count == 1 ? 2 : 1) }

    static func fontSize(spoken: Bool = VoiceOutput.isOn) -> CGFloat {
        13 * TextSize.saved.scale * VoiceOutput.textScale(on: spoken)
    }

    /// More of a long answer shows when none of it is said.
    static func lines(spoken: Bool = VoiceOutput.isOn) -> Int { spoken ? 12 : 24 }

    /// As wide as the text on one line, up to the bubble's width: a short
    /// "Stopped." gets a small bubble, a long answer wraps.
    static func textWidth(_ text: String) -> CGFloat {
        let font = NSFont.systemFont(ofSize: fontSize(of: text))
        let longest = text.split(separator: "\n").map {
            NSAttributedString(string: String($0), attributes: [.font: font]).size().width
        }.max() ?? 0
        return min(bubbleWidth, ceil(longest) + 1)
    }
    private let message = BuddyMessage()
    /// Bumped by every message, so only the latest one fades.
    private var said = 0
    private static let enabledKey = "buddyEnabled"
    private static let offset = CGPoint(x: 24, y: 24)
    private let model: SeedlingModel
    private var monitors: [Any] = []
    private var visible = false {
        didSet { if visible != oldValue { visibilityChanged?(visible ? place : nil) } }
    }
    /// Told where the seedling is when it appears, and nil when it goes: Groot's
    /// pointer keeps it company.
    var visibilityChanged: ((BuddyPlace?) -> Void)?
    private var place: BuddyPlace {
        let frame = panel.frame, top = CGDisplayBounds(CGMainDisplayID()).height
        return BuddyPlace(
            frame: CGRect(x: frame.minX, y: top - frame.maxY, width: frame.width, height: frame.height),
            flipped: message.flipped)
    }
    private lazy var panel: NSPanel = {
        let size = Seedling.size
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: size, height: size),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        // A soft shadow keeps it readable on any window it passes over.
        panel.contentView = hosting
        return panel
    }()

    private lazy var hosting = NSHostingView(rootView: BuddyView(model: model, message: message))

    init(model: SeedlingModel) {
        self.model = model
    }

    /// Shows `text` beside the seedling for long enough to read it, even once
    /// Groot is idle again. Says whether it could (the buddy may be off).
    @discardableResult
    func say(_ text: String) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard isEnabled, !text.isEmpty else { return false }
        said += 1
        let current = said
        message.text = text
        update()
        resize()
        DispatchQueue.main.asyncAfter(deadline: .now() + Panel.readingTime(text)) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.said == current else { return }
                self.message.text = nil
                self.resize()
                self.update()
            }
        }
        return true
    }

    private func resize() {
        hosting.layoutSubtreeIfNeeded()
        let size = hosting.fittingSize
        panel.setContentSize(size)
        if visible { follow() }
    }

    /// Whether the buddy appears at all; it is on until the user turns it off.
    var isEnabled: Bool { UserDefaults.standard.object(forKey: Self.enabledKey) as? Bool ?? true }

    func toggle() {
        UserDefaults.standard.set(!isEnabled, forKey: Self.enabledKey)
        update()
    }

    /// Shows or hides the buddy for Groot's state, which the model already holds.
    func update() {
        let wanted = isEnabled && (model.state != .idle || message.text != nil)
        if wanted && !visible {
            show()
        } else if !wanted && visible {
            hide()
        }
    }

    private func show() {
        // In place before anyone is told where it is.
        resize()
        follow()
        panel.orderFrontRegardless()
        visible = true
        let events: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .rightMouseDragged]
        // Mouse movement needs no permission; keys are never watched here.
        if let global = NSEvent.addGlobalMonitorForEvents(matching: events, handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.follow() }
        }) {
            monitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: events, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.follow() }
            return event
        }) {
            monitors.append(local)
        }
    }

    private func hide() {
        visible = false
        monitors.forEach(NSEvent.removeMonitor)
        monitors.removeAll()
        panel.orderOut(nil)
    }

    /// Below and to the right of the cursor (with the bubble), kept on the
    /// cursor's screen.
    private func follow() {
        let mouse = NSEvent.mouseLocation
        let size = panel.frame.size
        var origin = NSPoint(x: mouse.x + Self.offset.x, y: mouse.y - Self.offset.y - size.height)
        var flipped = false
        if let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })?.visibleFrame {
            if origin.x + size.width > screen.maxX {
                origin.x = mouse.x - Self.offset.x - size.width
                flipped = true
            }
            if origin.y < screen.minY { origin.y = mouse.y + Self.offset.y }
            origin.x = min(max(origin.x, screen.minX), screen.maxX - size.width)
            origin.y = min(max(origin.y, screen.minY), screen.maxY - size.height)
        }
        if message.flipped != flipped { message.flipped = flipped }
        panel.setFrameOrigin(origin)
    }
}

enum BuddyTests {
    @MainActor static func run() -> Bool {
        // Arrange
        let long = String(repeating: "Groot opened the page and found three results. ", count: 5)
        let size: (String) -> CGSize = { text in
            let message = BuddyMessage()
            message.text = text
            let view = NSHostingView(rootView: BuddyView(model: SeedlingModel(), message: message))
            return view.fittingSize
        }

        // Act
        let short = size("Stopped.")
        let wrapped = size(long)

        // Assert
        let checks = [
            ("a short message gets a small bubble", short.width < Seedling.size + 120),
            ("a long message wraps", wrapped.height > Seedling.size + 40),
            ("a response is written larger when it isn't said", Buddy.fontSize(spoken: false) > Buddy.fontSize(spoken: true)),
            ("and more of it shows", Buddy.lines(spoken: false) > Buddy.lines(spoken: true)),
            ("and for longer", Panel.readingTime(long, spoken: false) > Panel.readingTime(long, spoken: true)),
            ("an emoji by itself is shown larger", Buddy.fontSize(of: "😄") > Buddy.fontSize(of: "Hi")),
            ("a long message keeps to the bubble's width", wrapped.width <= Seedling.size + Buddy.bubbleWidth + 60),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") buddy: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
