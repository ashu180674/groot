// What a task does once the user has gone to another app.
//
// Groot doesn't pull its app back in front of theirs just to look. It reads the
// window where it is, on whatever desktop: as a picture of that window alone,
// or, for a covered browser or Electron window, as text (ControlOutline.swift),
// because those stop drawing while nobody can see them. A plain click on a
// control goes to it through Accessibility, which reaches a covered window too.
//
// What macOS allows only in front (typing, keys, scrolling, dragging, a menu)
// waits until the user comes back or takes their hands off the keyboard for a
// while. They then get their app back as soon as the step is done.

import AppKit
import ApplicationServices
import ScreenCaptureKit

/// Tells an app the user went to from one that a step put in front.
struct Whereabouts {
    private var latest: (app: pid_t, byUser: Bool)?
    /// The app Groot is giving back to the user: theirs, whoever moved it.
    private var returning: pid_t?

    /// `app` came to the front; `hands` whether the user had just clicked,
    /// pressed a key or swiped, as switching apps takes.
    mutating func cameForward(_ app: pid_t, hands: Bool) {
        latest = (app, hands || app == returning)
        returning = nil
    }

    mutating func givingBack(to app: pid_t) { returning = app }

    /// Whether the user is in another app than the task's, by their own doing.
    /// Groot's own panel is no place to work in.
    func isAway(from task: pid_t, front: pid_t?, own: pid_t) -> Bool {
        guard let front, front != task, front != own, let latest else { return false }
        return latest.app == front && latest.byUser
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        // Arrange
        let own: pid_t = 1, task: pid_t = 2, user: pid_t = 3
        func away(_ front: pid_t, _ change: (inout Whereabouts) -> Void) -> Bool {
            var place = Whereabouts()
            change(&place)
            return place.isAway(from: task, front: front, own: own)
        }

        // Act & Assert
        let checks = [
            ("nobody has moved", !away(user) { _ in }),
            ("the user switched apps", away(user) { $0.cameForward(user, hands: true) }),
            ("a step opened another app", !away(user) { $0.cameForward(user, hands: false) }),
            ("the user came back", !away(task) {
                $0.cameForward(user, hands: true)
                $0.cameForward(task, hands: true)
            }),
            ("Groot's own panel", !away(own) { $0.cameForward(own, hands: true) }),
            ("their app given back after a step", away(user) {
                $0.cameForward(task, hands: false)
                $0.givingBack(to: user)
                $0.cameForward(user, hands: false)
            }),
            ("a later app isn't theirs for that", !away(user) {
                $0.givingBack(to: 4)
                $0.cameForward(4, hands: false)
                $0.cameForward(user, hands: false)
            }),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") whereabouts: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}

/// Follows which app the user is in while a task runs.
@MainActor
final class UserPlace {
    private var whereabouts = Whereabouts()
    private var activations: NSObjectProtocol?

    /// Switching apps takes a click, a key or a swipe this recent.
    private static let justNow = 1.5
    /// How long the user's hands must be still before a step may take the front.
    private static let pause = 3.0
    /// A swipe to another desktop, which `CGEventType` has no name for. Its
    /// "gesture" (29) is any touch of the trackpad, and says nothing.
    private static let swipes = [CGEventType(rawValue: 30)].compactMap { $0 }

    func begin() {
        guard activations == nil else { return }
        whereabouts = Whereabouts()
        activations = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            MainActor.assumeIsolated {
                guard let app else { return }
                self?.whereabouts.cameForward(app.processIdentifier, hands: Self.handsMoved())
            }
        }
    }

    func end() {
        activations.map(NSWorkspace.shared.notificationCenter.removeObserver)
        activations = nil
    }

    func isAway(from task: NSRunningApplication?) -> Bool {
        guard let task, !task.isTerminated else { return false }
        return whereabouts.isAway(
            from: task.processIdentifier, front: NSWorkspace.shared.frontmostApplication?.processIdentifier,
            own: getpid())
    }

    /// Puts the user's app back in front. macOS doesn't let an app in the
    /// background activate another, so this goes through Accessibility.
    func giveBack(to app: NSRunningApplication) {
        guard !app.isTerminated else { return }
        whereabouts.givingBack(to: app.processIdentifier)
        AXUIElementSetAttributeValue(
            AXUIElementCreateApplication(app.processIdentifier), kAXFrontmostAttribute as CFString, kCFBooleanTrue)
    }

    /// Whether the user has touched neither keyboard nor mouse for a while.
    static func handsAreStill() -> Bool {
        !CGEventSource.buttonState(.hidSystemState, button: .left)
            && [CGEventType.keyDown, .leftMouseDown, .scrollWheel, .mouseMoved].allSatisfy { since($0) > pause }
    }

    /// Whether the user switched apps themselves in the last `elapsed`: with a
    /// click, or just now by letting go of ⌘ after ⌘⇥.
    static func switched(within elapsed: Duration) -> Bool {
        since(.leftMouseDown) * 1000 < Double(Controller.ms(elapsed)) || since(.flagsChanged) < 0.3
    }

    private static func handsMoved() -> Bool {
        ([.keyDown, .flagsChanged, .leftMouseDown, .leftMouseUp] + swipes).contains { since($0) < justNow }
    }

    /// Asked of the hardware, so the clicks and keys Groot sends never count.
    private static func since(_ type: CGEventType) -> Double {
        CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: type)
    }
}

/// A task's window that other windows may cover, or that is on another desktop.
struct WindowBehind {
    let app: NSRunningApplication
    let element: AXUIElement
    /// As the window list has it: its id and place.
    let window: ControlWindow

    var name: String { app.localizedName ?? "That app" }

    /// The window `app` works in, on whatever desktop: Accessibility lists only
    /// those of the desktop that is showing, but names the main one anywhere.
    @MainActor static func main(of app: NSRunningApplication) -> WindowBehind? {
        let pid = app.processIdentifier
        let root = AXUIElementCreateApplication(pid)
        guard
            let element = [kAXFocusedWindowAttribute, kAXMainWindowAttribute].lazy.compactMap({ AX.element(root, $0) })
                .first(where: { (AX.value($0, kAXMinimizedAttribute) as? Bool) != true }),
            let frame = AX.frame(element)
        else { return nil }
        let title = AX.string(element, kAXTitleAttribute) ?? ""
        let listing = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] ?? []
        let same = listing.filter { info in
            info[kCGWindowOwnerPID as String] as? pid_t == pid && info[kCGWindowLayer as String] as? Int == 0
                && ControlWindow.isSeen(info)
                && (info[kCGWindowBounds as String] as? NSDictionary)
                    .flatMap { CGRect(dictionaryRepresentation: $0) } == frame
        }
        // Windows that fill the screen all have one frame: the title tells them apart.
        let found = same.first { $0[kCGWindowName as String] as? String == title } ?? same.first
        guard let id = found?[kCGWindowNumber as String] as? CGWindowID else { return nil }
        return WindowBehind(app: app, element: element, window: ControlWindow(pid: pid, id: id, layer: 0, frame: frame))
    }

    /// Whether no part of it is on screen: covered, or on another desktop.
    @MainActor var isHidden: Bool {
        let windows = ControlWindow.visible().filter { $0.layer == 0 }
        guard let place = windows.firstIndex(where: { $0.id == window.id }) else { return true }
        return Covering.hides(windows[place].frame, behind: windows[..<place].map(\.frame))
    }

    /// Browsers made from Chrome and Electron apps don't draw a page nobody can
    /// see, so a picture of it is an old one.
    @MainActor var stopsDrawing: Bool {
        if Elements.isChromium(app.processIdentifier) { return true }
        let electron = app.bundleURL?.appending(path: "Contents/Frameworks/Electron Framework.framework")
        return electron.map { FileManager.default.fileExists(atPath: $0.path) } == true
    }

    /// Reading a big page takes a second or more: never on the main thread.
    private static let queue = DispatchQueue(label: "local.groot.behind", qos: .userInitiated)

    static func offMain<T>(_ work: @escaping () -> T) async -> T {
        await withCheckedContinuation { continuation in
            queue.async { continuation.resume(returning: work()) }
        }
    }

    /// What the window says now. Its page comes before the browser around it.
    @MainActor func read() async -> WindowOutline {
        let element = element, lazily = stopsDrawing && isHidden
        let inBrowser = Elements.isChromium(app.processIdentifier)
        return await Self.offMain {
            var outline = WindowOutline.read(element)
            if lazily, !outline.pages.isEmpty {
                // They also hold back what changed on a page until it is acted on.
                for page in outline.pages { AXUIElementPerformAction(page, "AXScrollToVisible" as CFString) }
                usleep(50_000)
                outline = WindowOutline.read(element)
            }
            return inBrowser ? outline.pageFirst() : outline
        }
    }

    /// A picture of this window alone, whatever covers it.
    @MainActor func filter() async throws -> SCContentFilter {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let shown = content.windows.first(where: { $0.windowID == window.id }) else {
            throw HelperError("\(name)'s window has closed.")
        }
        return SCContentFilter(desktopIndependentWindow: shown)
    }

    /// The control a click means: the only one called `name`, else the one at `point`.
    func control(named name: String?, at point: CGPoint?, in outline: WindowOutline) throws -> OutlineItem? {
        if let name, outline.hasNamedControl(name) { return try outline.control(named: name) }
        return point.flatMap { control(at: $0, in: outline) }
    }

    /// The rules' word on pressing `control`, by any name it goes by. The user
    /// is looking at something else, so more words ask than in front; a tab or
    /// a fold only shows something.
    func decision(on control: OutlineItem, as name: String?) -> ControlDecision {
        for label in control.names + [name].compactMap({ $0 }) {
            let spot = Spot(label: label, app: self.name, bundleID: app.bundleIdentifier ?? "")
            let onlyShows = [.control("tab"), .control("disclosure")].contains(control.kind)
            let decision =
                onlyShows
                ? ControlRules.click(spot) : ControlRules.pressUnseen(spot, isButton: control.kind != .control("link"))
            if decision != .allow { return decision }
        }
        return .allow
    }

    private func control(at point: CGPoint, in outline: WindowOutline) -> OutlineItem? {
        var found: AXUIElement?
        let root = AXUIElementCreateApplication(app.processIdentifier)
        guard AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &found) == .success else {
            return nil
        }
        for _ in 0..<5 {
            guard let element = found else { return nil }
            if let item = outline.items.first(where: { $0.element.map { CFEqual($0, element) } == true }),
                item.kind != .text
            {
                return item.isControl && !item.states.contains("disabled") ? item : nil
            }
            if Self.offersPress(element) { return nil }
            found = AX.element(element, kAXParentAttribute)
        }
        return nil
    }

    static func offersPress(_ element: AXUIElement) -> Bool {
        var names: CFArray?
        return AXUIElementCopyActionNames(element, &names) == .success
            && (names as? [String] ?? []).contains(kAXPressAction)
    }
}

extension WindowOutline {
    /// Its first lines, as many as the model gets at once.
    func start() -> String {
        guard !lines.isEmpty else { return "(Nothing in this window can be read.)" }
        var used = 0
        let fitting = lines.prefix { line in
            used += line.count + 1
            return used <= Self.textLimit
        }
        let more = fitting.count < lines.count || cut
        return fitting.joined(separator: "\n") + (more ? "\n(It goes on: wait_for finds words further down.)" : "")
    }
}
