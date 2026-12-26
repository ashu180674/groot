// Reaching a browser that stays behind the user's windows (ControlBackground.swift).
//
// A browser made from Chrome shows its pages to Accessibility only once it was
// asked to and has then been on screen. So Groot asks while the user has it in
// front, and doesn't take it back after each task: a later one can then read
// the page where it is, without showing the window. Being asked costs a
// browser some speed, so it starts with the user's first task in the background.
// Electron apps aren't asked ahead: some, such as VS Code, take it for a screen
// reader and change how they look.
//
// An address handed to a browser brings it forward, from another desktop if need
// be, and so does one given to it by an Apple event, or its New Tab button. What
// is entered in its address bar doesn't. So the address is put there through
// Accessibility, and ⌥Return, which opens it in a new tab, is sent to the browser
// alone. It is the one key Groot sends to an app behind, and only while the
// address bar is where the browser's keys go and holds that address.

import AppKit
import ApplicationServices

/// Asks browsers for their pages while the user has them in front.
@MainActor
final class BrowsersAhead {
    /// Whether the user has had a task in the background, kept on this Mac.
    private static let usedKey = "hadBackgroundTask"
    private var activations: NSObjectProtocol?

    /// Groot started: goes on where it was.
    func start() {
        guard UserDefaults.standard.bool(forKey: Self.usedKey), activations == nil else { return }
        activations = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            MainActor.assumeIsolated { Self.ask(app) }
        }
        NSWorkspace.shared.runningApplications.forEach(Self.ask)
    }

    func taskStarted() {
        UserDefaults.standard.set(true, forKey: Self.usedKey)
        start()
    }

    /// Groot is quitting: browsers are left as it found them.
    func stop() {
        activations.map(NSWorkspace.shared.notificationCenter.removeObserver)
        activations = nil
        PageAccess.close(for: .ahead)
    }

    private static func ask(_ app: NSRunningApplication?) {
        guard Permissions.accessibility, let app, app.activationPolicy == .regular,
            ControlRules.app(app.bundleIdentifier ?? "") == .allow, Elements.isChromium(app.processIdentifier)
        else { return }
        PageAccess.open(app.processIdentifier, by: .enhanced, for: .ahead)
    }
}

/// A new tab in a browser's window, wherever that is. Not for the main thread:
/// it waits for the browser to answer.
enum BrowserTab {
    private static let returnKey: CGKeyCode = 36
    /// How long the address bar may take to have the keys, and the address.
    private static let answerWithin = 1.0

    /// Opens `url` from the address bar of `window`. False when it has none, as in
    /// a browser not made from Chrome, or didn't take the address: nothing opened.
    static func open(_ url: URL, in window: AXUIElement, of pid: pid_t) -> Bool {
        guard let bar = addressBar(in: window) else { return false }
        let before = AX.string(bar, kAXValueAttribute) ?? ""
        let address = url.absoluteString
        AXUIElementSetAttributeValue(bar, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        guard waited({ hasKeys(bar, of: pid) }) else { return false }
        // A space at the end keeps the browser from completing it to another address.
        AXUIElementSetAttributeValue(bar, kAXValueAttribute as CFString, "\(address) " as CFString)
        guard waited({ holds(AX.string(bar, kAXValueAttribute), address) }), hasKeys(bar, of: pid),
            // The user may just have come to this browser: the bar is theirs then.
            NSWorkspace.shared.frontmostApplication?.processIdentifier != pid
        else {
            AXUIElementSetAttributeValue(bar, kAXValueAttribute as CFString, before as CFString)
            return false
        }
        for isDown in [true, false] {
            let key = CGEvent(keyboardEventSource: nil, virtualKey: returnKey, keyDown: isDown)
            key?.flags = .maskAlternate
            key?.postToPid(pid)
        }
        // The new tab has the bar next, with the address as the browser shows it.
        // Sent is sent: opening it once more another way could give two tabs.
        _ = waited { !holds(AX.string(bar, kAXValueAttribute), address) || !hasKeys(bar, of: pid) }
        return true
    }

    /// The text field in the window's toolbar, never one on a page.
    private static func addressBar(in window: AXUIElement) -> AXUIElement? {
        first(in: window, depth: 14) { AX.string($0, kAXRoleAttribute) == kAXToolbarRole }
            .flatMap { first(in: $0, depth: 4) { AX.string($0, kAXRoleAttribute) == kAXTextFieldRole } }
    }

    private static func first(in element: AXUIElement, depth: Int, where wanted: (AXUIElement) -> Bool) -> AXUIElement? {
        if wanted(element) { return element }
        guard depth > 0, AX.string(element, kAXRoleAttribute) != "AXWebArea" else { return nil }
        for child in AX.children(element) {
            if let found = first(in: child, depth: depth - 1, where: wanted) { return found }
        }
        return nil
    }

    private static func hasKeys(_ bar: AXUIElement, of pid: pid_t) -> Bool {
        AX.element(AXUIElementCreateApplication(pid), kAXFocusedUIElementAttribute).map { CFEqual($0, bar) } ?? false
    }

    private static func holds(_ value: String?, _ address: String) -> Bool {
        value?.trimmingCharacters(in: .whitespaces) == address
    }

    private static func waited(_ isSo: () -> Bool) -> Bool {
        let end = Date(timeIntervalSinceNow: answerWithin)
        while !isSo() {
            guard Date() < end else { return false }
            usleep(50_000)
        }
        return true
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let checks = [
            ("the address as it was put", holds("https://example.com/a ", "https://example.com/a")),
            ("one the browser completed", !holds("https://example.com/abc", "https://example.com/a")),
            ("an empty bar", !holds(nil, "https://example.com/a")),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") tab: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
