// Doing a task in windows behind the others, while the user works in front.
//
// For a task the user asked for "in the background". Nothing here moves the
// pointer or types (but for the key that opens an address, BrowsersBehind.swift), or brings a window forward for more than the moment told of
// below: a window is read as text (ControlOutline.swift) and a control in it is
// pressed by its name, both through Accessibility, which reaches a covered
// window too. What needs the front (typing, keys, scrolling, a click at a
// position) isn't offered.
//
// Steps run only while the helper follows a background task (`begin` to
// `end`), and stop for good when the user stops it. Nobody is watching, so
// ControlRules asks about more kinds of button than in front, on a card that
// waits for its turn: it never takes the keyboard, the voice or the place of
// anything the user is doing with Groot. Esc belongs to the question in front.
//
// Browsers and Electron apps have two habits of their own. While no part of
// a window is on screen, they hold back what changed on its page until the page
// is next acted on, so it is asked to scroll to where it is before it is read.
// And they show a page to Accessibility only once it has been on screen, so a
// browser is asked ahead, while the user has it in front (BrowsersBehind.swift).
// Where that came too late, a window on this desktop is shown for a moment, when
// the user's hands are off the keyboard. One on another desktop never is, which
// would slide the user's away: the task waits a while for them to pass by.
//
// A page is opened as a new tab, which leaves the browser where it is. Apps that
// can't do that come forward by themselves. The app the user was in is then put
// back in front, unless they went there themselves.

import AppKit
import ApplicationServices

@MainActor
final class BackgroundController {
    private enum State: Equatable { case idle, active(String), stopped(String) }

    private var state = State.idle
    private let panel: Panel
    /// Whether a card may show: no question is being asked or answered in front.
    private let canAsk: () -> Bool
    /// The window the task works in, by app: found once, it stays reachable
    /// whatever covers it.
    private var windows: [pid_t: AXUIElement] = [:]
    /// Apps already asked to show their web pages to Accessibility.
    private var asked: Set<pid_t> = []
    /// The web pages last seen in an app's window.
    private var pages: [pid_t: [AXUIElement]] = [:]
    private var place: Place?
    private var activations: NSObjectProtocol?
    /// Reading a big page takes a second or more: never on the main thread.
    private let queue = DispatchQueue(label: "local.groot.background", qos: .userInitiated)

    /// How long a step waits for the user, to answer a card or to stop typing,
    /// before it is given up.
    private static let answerWithin = Duration.seconds(600)
    /// How long the user's hands must have been still for a window to be shown.
    private static let stillFor = 0.8
    /// How long a page may take to appear once it is asked for.
    private static let pageWithin = Duration.seconds(3)
    /// How long the task waits for the user to have a window on another desktop
    /// in front, so that its page can be read.
    private static let visitWithin = Duration.seconds(60)

    init(panel: Panel, canAsk: @escaping () -> Bool) {
        self.panel = panel
        self.canAsk = canAsk
    }

    // MARK: The task

    /// It is this task's turn: its steps may run.
    func begin(_ task: String) {
        state = .active(task)
        activations = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            MainActor.assumeIsolated { self?.activated(app) }
        }
    }

    /// The task is over: apps get back the settings Groot changed for it.
    func end(_ task: String) {
        guard state == .active(task) || state == .stopped(task) else { return }
        state = .idle
        activations.map(NSWorkspace.shared.notificationCenter.removeObserver)
        activations = nil
        place = nil
        windows = [:]
        asked = []
        pages = [:]
        PageAccess.close(for: .background)
    }

    /// The user stopped it: every further step is refused.
    func stop(_ task: String) {
        if state == .active(task) { state = .stopped(task) }
    }

    func handle(_ command: JSON) async -> JSON {
        let started = ContinuousClock.now
        let action = command["action"] as? String ?? "?"
        var reply: JSON
        do {
            reply = try await respond(action, command)
            reply["ok"] = true
        } catch {
            reply = ["ok": false, "error": (error as? HelperError)?.description ?? "That step failed: \(error)"]
        }
        let took = Controller.ms(ContinuousClock.now - started)
        // The step's kind and outcome only: its reason may name what is in the window.
        let outcome = (reply["ok"] as? Bool) == true ? "ok" : "refused or failed"
        HelperLog.info("background step \(action) \(outcome) in \(took) ms")
        reply["timing"] = ["act": took]
        return reply
    }

    private func respond(_ action: String, _ command: JSON) async throws -> JSON {
        if action == "interrupt" {
            if case .active(let task) = state { stop(task) }
            return ["note": "Stopped."]
        }
        try checkActive()
        if action == "windows" { return ["note": Controller.windowList()] }
        if action == "confirm" {
            switch try await ask(try Controller.string(command, "text")) {
            case .yes: return ["note": "The user said yes: go ahead."]
            case .no: return ["note": "The user said no: stop and tell them."]
            case .nothing: return ["note": "The user didn't answer. Leave that step out and say what is left."]
            }
        }
        guard Permissions.accessibility else {
            throw HelperError("Groot needs Accessibility to act on this Mac: grant it from Groot's menu.")
        }
        switch action {
        case "look":
            let window = try await window(command)
            let outline = try await read(window)
            let text = Self.text(outline, of: window, find: Controller.optionalString(command, "find"))
            return shown("", window, outline, text)
        case "press":
            return try await press(try Controller.string(command, "element"), in: try await window(command))
        case "wait_for":
            let seconds = min(600, max(1, (command["seconds"] as? NSNumber)?.doubleValue ?? 60))
            return try await waitFor(try Controller.string(command, "text"), seconds, in: command)
        case "open_app":
            return try await openApp(try Controller.string(command, "name"))
        case "open_url":
            return try await openURL(try Controller.string(command, "url"), in: Controller.optionalString(command, "app"))
        default:
            throw HelperError("Groot's helper doesn't know the background step “\(action)”.")
        }
    }

    private func checkActive() throws {
        switch state {
        case .idle: throw HelperError("Groot works in the background only on a task the helper is following.")
        case .stopped: throw HelperError("The user stopped the task. Stop and say so.")
        case .active: break
        }
    }

    // MARK: Steps

    private func press(_ name: String, in window: Window) async throws -> JSON {
        let before = try await read(window)
        var control = try before.control(named: name)
        if case .confirm(let what, _) = try Self.decision(control, as: name, in: window) {
            switch try await ask(what) {
            case .yes: break
            case .no: throw HelperError("The user said no to: \(what). Stop and tell them.")
            case .nothing: throw HelperError("The user didn't answer: \(what). Leave it out and say what is left.")
            }
            // The window may have changed while the card was up: only the very
            // control the user said yes to is pressed.
            let now = try await read(window).control(named: name)
            guard now.names == control.names, now.kind == control.kind else {
                throw HelperError("“\(name)” changed before Groot could press it. Look at the window again.")
            }
            control = now
        }
        try checkActive()
        if !control.inPage, control.names.contains(where: { $0.lowercased() == "new tab" }),
            Elements.isChromium(window.app.processIdentifier)
        {
            throw HelperError(
                "“\(control.name)” would bring \(window.name) in front of the user. Open the page itself, by its address: "
                    + "it gets a tab of its own behind the other windows.")
        }
        guard let element = control.element, try await canPress(element, in: window) else {
            throw HelperError("“\(control.name)” can't be pressed from behind. That needs the window in front.")
        }
        keepPlace(from: window.app.bundleIdentifier, for: .seconds(3))
        let result = await offMain {
            // An app that opens a dialog of its own answers late.
            AXUIElementSetMessagingTimeout(element, 5)
            return AXUIElementPerformAction(element, kAXPressAction as CFString)
        }
        let note: String
        switch result {
        case .success: note = "Pressed “\(control.name)”."
        // Never pressed again: it may well have worked.
        case .cannotComplete: note = "Pressed “\(control.name)”, but \(window.name) didn't say whether it worked."
        case .invalidUIElement: throw HelperError("“\(control.name)” went away before Groot could press it.")
        default: throw HelperError("\(window.name) didn't let Groot press “\(control.name)”.")
        }
        let (after, changed) = try await settled(window, from: before)
        // The same window, by the title it has now, unless the press closed it.
        guard let now = try? await self.window(of: window.app, title: nil) else {
            return ["note": "\(note) That window closed, and \(window.name) has no other."]
        }
        guard CFEqual(now.element, window.element) else {
            return shown("\(note) That window closed. This is another one.", now, try await read(now))
        }
        return shown(changed ? note : "\(note) Nothing changed in the window.", now, after)
    }

    /// Whether `element` can be pressed. On a page that was just opened, a
    /// control may be listed a little before it can.
    private func canPress(_ element: AXUIElement, in window: Window) async throws -> Bool {
        let known = pages[window.app.processIdentifier] ?? []
        let end = ContinuousClock.now + .seconds(1)
        while !(await offMain { Self.offersPress(element) }) {
            guard ContinuousClock.now < end else { return false }
            try await pause(.milliseconds(150))
            await offMain { Self.refresh(known) }
        }
        return true
    }

    /// The rules' word on pressing `control`, by any name it goes by.
    private static func decision(_ control: OutlineItem, as name: String, in window: Window) throws -> ControlDecision {
        for label in control.names + [name] {
            let spot = Spot(label: label, app: window.name, bundleID: window.app.bundleIdentifier ?? "")
            // A tab or a fold only shows something else.
            let decision =
                [.control("tab"), .control("disclosure")].contains(control.kind)
                ? ControlRules.click(spot)
                : ControlRules.pressUnseen(spot, isButton: control.kind != .control("link"))
            if case .refuse(let reason) = decision { throw HelperError(reason) }
            if decision != .allow { return decision }
        }
        return .allow
    }

    private func waitFor(_ text: String, _ seconds: Double, in command: JSON) async throws -> JSON {
        let started = ContinuousClock.now
        let limit = Duration.seconds(seconds)
        while true {
            let window = try await window(command)
            let outline = try await read(window)
            if outline.says(text) { return shown("“\(text)” is there.", window, outline) }
            let waited = ContinuousClock.now - started
            guard waited < limit else {
                throw HelperError("“\(text)” didn't appear within \(Int(seconds.rounded())) s.")
            }
            // Reading costs the app something: seldom, once the wait is long.
            try await pause(min(waited < .seconds(20) ? .milliseconds(700) : .seconds(3), limit - waited))
        }
    }

    private func openApp(_ name: String) async throws -> JSON {
        let url = try Apps.find(name)
        let named = url.deletingPathExtension().lastPathComponent
        let isRunning = { (app: NSRunningApplication) in
            app.bundleURL?.standardizedFileURL == url.standardizedFileURL && app.activationPolicy == .regular
        }
        if let app = NSWorkspace.shared.runningApplications.first(where: isRunning),
            let window = try? await window(of: app, title: nil)
        {
            return shown("\(named) is already open.", window, try await read(window))
        }
        keepPlace(from: Bundle(url: url)?.bundleIdentifier, for: .seconds(10))
        let app = try await NSWorkspace.shared.openApplication(at: url, configuration: Self.behind)
        let end = ContinuousClock.now + .seconds(10)
        while ContinuousClock.now < end {
            if let window = try? await window(of: app, title: nil) {
                let (outline, _) = try await settled(window, from: WindowOutline(items: []))
                return shown("Opened \(named) behind the other windows.", window, outline)
            }
            try await pause(.milliseconds(200))
        }
        return ["note": "Opened \(named), but it has no window yet."]
    }

    private func openURL(_ address: String, in appName: String?) async throws -> JSON {
        let (url, browser) = try Apps.browser(for: address, named: appName)
        let named = browser.deletingPathExtension().lastPathComponent
        // A page opens in the browser's front window, which would be theirs.
        guard NSWorkspace.shared.frontmostApplication?.bundleURL?.standardizedFileURL != browser.standardizedFileURL
        else { throw HelperError("The user is working in \(named). Opening a page there would take their place.") }
        keepPlace(from: Bundle(url: browser)?.bundleIdentifier, for: .seconds(10))
        let app = try await open(url, in: browser)
        windows[app.processIdentifier] = nil
        let end = ContinuousClock.now + .seconds(10)
        while ContinuousClock.now < end {
            if let window = try? await window(of: app, title: nil) {
                let (outline, _) = try await settled(window, from: WindowOutline(items: []), patience: .seconds(10))
                let now = try await self.window(of: app, title: nil)
                return shown("Opened the address in \(named), behind the other windows.", now, outline)
            }
            try await pause(.milliseconds(200))
        }
        return ["note": "Opened the address in \(named), but it has no window yet."]
    }

    /// Opens `url` in a new tab where the browser is, or as any app would, unless
    /// that would slide the user's desktop away.
    private func open(_ url: URL, in browser: URL) async throws -> NSRunningApplication {
        let running = NSWorkspace.shared.runningApplications.first {
            $0.bundleURL?.standardizedFileURL == browser.standardizedFileURL
        }
        if let running, let window = try? await window(of: running, title: nil) {
            let pid = running.processIdentifier
            if Elements.isChromium(pid), await offMain({ BrowserTab.open(url, in: window.element, of: pid) }) {
                return running
            }
            guard Self.isShowing(window.frame, of: running) else {
                throw HelperError(
                    "Opening a page would bring \(window.name) forward from another desktop, so Groot didn't. "
                        + "That needs the user to have \(window.name) on this desktop, or in front.")
            }
        }
        return try await NSWorkspace.shared.open([url], withApplicationAt: browser, configuration: Self.behind)
    }

    private static var behind: NSWorkspace.OpenConfiguration {
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = false
        return configuration
    }

    // MARK: Windows

    private struct Window {
        let app: NSRunningApplication
        let element: AXUIElement
        let frame: CGRect?
        let title: String
        /// The app's other windows, by title.
        let others: [String]

        var name: String { app.localizedName ?? "That app" }
    }

    private func window(_ command: JSON) async throws -> Window {
        let app = try Apps.running(try Controller.string(command, "app"))
        return try await window(of: app, title: Controller.optionalString(command, "title"))
    }

    /// The window `title` names, else the one this task works in, else the
    /// app's main one. Later steps stay in it.
    private func window(of app: NSRunningApplication, title: String?) async throws -> Window {
        let pid = app.processIdentifier
        let name = app.localizedName ?? "That app"
        guard !app.isTerminated else { throw HelperError("\(name) has quit.") }
        let current = title == nil ? windows[pid] : nil
        let found = await offMain {
            Self.find(title, current: current, in: pid).map { found, all in
                Window(
                    app: app, element: found, frame: AX.frame(found), title: AX.string(found, kAXTitleAttribute) ?? "",
                    others: all.filter { !CFEqual($0, found) }.compactMap { AX.string($0, kAXTitleAttribute) }
                        .filter { !$0.isEmpty })
            }
        }
        guard let found else {
            throw HelperError(title.map { "\(name) has no window titled like “\($0)” on this desktop." } ?? "\(name) has no open window.")
        }
        windows[pid] = found.element
        return found
    }

    /// The window wanted, and all of the app's.
    private nonisolated static func find(_ title: String?, current: AXUIElement?, in pid: pid_t)
        -> (AXUIElement, [AXUIElement])?
    {
        let app = AXUIElementCreateApplication(pid)
        // An app lists only its windows on the desktop the user is on, but
        // names its main one wherever that is.
        var all = AX.value(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
        let main = [kAXMainWindowAttribute, kAXFocusedWindowAttribute].compactMap { AX.element(app, $0) }
        for window in main + [current].compactMap({ $0 }) where !all.contains(where: { CFEqual($0, window) }) {
            all.append(window)
        }
        all = all.filter(isOpen)
        if let title {
            let wanted = title.lowercased()
            return all.first { AX.string($0, kAXTitleAttribute)?.lowercased().contains(wanted) == true }.map { ($0, all) }
        }
        if let current, isOpen(current) { return (current, all) }
        return (main.first(where: isOpen) ?? all.first).map { ($0, all) }
    }

    private nonisolated static func isOpen(_ window: AXUIElement) -> Bool {
        AX.string(window, kAXRoleAttribute) == kAXWindowRole
    }

    private nonisolated static func offersPress(_ element: AXUIElement) -> Bool {
        var names: CFArray?
        return AXUIElementCopyActionNames(element, &names) == .success
            && (names as? [String] ?? []).contains(kAXPressAction)
    }

    /// Whether an app's window at `frame` is on the desktop the user sees, covered or not.
    private static func isShowing(_ frame: CGRect?, of app: NSRunningApplication) -> Bool {
        ControlWindow.visible().contains { $0.layer == 0 && $0.pid == app.processIdentifier && $0.frame == frame }
    }

    /// Whether no part of an app's window at `frame` is on screen: it is
    /// covered, minimized or on another desktop.
    private static func isHidden(_ frame: CGRect?, of app: NSRunningApplication) -> Bool {
        let windows = ControlWindow.visible().filter { $0.layer == 0 }
        guard let place = windows.firstIndex(where: { $0.pid == app.processIdentifier && $0.frame == frame })
        else { return true }
        return Covering.hides(windows[place].frame, behind: windows[..<place].map(\.frame))
    }

    // MARK: Reading

    /// How this app is asked to show its web pages, if it has to be.
    private static func way(to app: NSRunningApplication) -> PageAccess.Way? {
        if Elements.isChromium(app.processIdentifier) { return .enhanced }
        let electron = app.bundleURL?.appendingPathComponent("Contents/Frameworks/Electron Framework.framework")
        return electron.map { FileManager.default.fileExists(atPath: $0.path) } == true ? .manual : nil
    }

    /// The window as it is now, with its web page if it has one.
    private func read(_ window: Window) async throws -> WindowOutline {
        let element = window.element
        guard let way = Self.way(to: window.app) else { return await offMain { WindowOutline.read(element) } }
        let pid = window.app.processIdentifier
        let hidden = Self.isHidden(window.frame, of: window.app)
        let known = pages[pid] ?? []
        let first = asked.insert(pid).inserted
        var outline: WindowOutline
        if first {
            PageAccess.open(pid, by: way, for: .background)
            outline = try await page(of: window, within: hidden ? .seconds(1) : Self.pageWithin)
        } else {
            outline = await offMain {
                if hidden { Self.refresh(known) }
                return WindowOutline.read(element)
            }
        }
        pages[pid] = outline.pages
        // The first page, or one a link opened, while nobody could see it.
        if hidden, !outline.hasPage, first || !known.isEmpty {
            if !Self.isShowing(window.frame, of: window.app) {
                outline = try await page(of: window, within: Self.visitWithin, every: .seconds(1))
            } else if try await stillHands() {
                outline = try await glimpse(window)
            }
            pages[pid] = outline.pages
        }
        return outline
    }

    /// Has pages nobody can see send what changed on them, and waits for it.
    private nonisolated static func refresh(_ pages: [AXUIElement]) {
        for page in pages { AXUIElementPerformAction(page, "AXScrollToVisible" as CFString) }
        if !pages.isEmpty { usleep(50_000) }
    }

    /// Waits for a moment to show a window in: nothing of Groot's is on screen,
    /// and the user isn't typing or clicking, which would land in that window.
    private func stillHands() async throws -> Bool {
        let end = ContinuousClock.now + Self.answerWithin
        while ContinuousClock.now < end {
            try checkActive()
            if canAsk(), !panel.isVisible, Self.handsAreStill() { return true }
            try await pause(.milliseconds(100))
        }
        return false
    }

    private static func handsAreStill() -> Bool {
        let state = CGEventSourceStateID.combinedSessionState
        return !CGEventSource.buttonState(state, button: .left)
            && [CGEventType.keyDown, .leftMouseDown, .scrollWheel].allSatisfy {
                CGEventSource.secondsSinceLastEventType(state, eventType: $0) > stillFor
            }
    }

    /// Brings `window` to the front until its page can be read, and gives the
    /// user their app back.
    private func glimpse(_ window: Window) async throws -> WindowOutline {
        place = nil
        let user = NSWorkspace.shared.frontmostApplication
        defer { user.map(Self.bringForward) }
        let element = window.element
        _ = await offMain { AXUIElementPerformAction(element, kAXRaiseAction as CFString) }
        Self.bringForward(window.app)
        return try await page(of: window, within: Self.pageWithin)
    }

    /// Reads `window` until its page is there and can be pressed.
    private func page(
        of window: Window, within patience: Duration, every step: Duration = .milliseconds(150)
    ) async throws -> WindowOutline {
        let element = window.element
        let end = ContinuousClock.now + patience
        var last = -1
        while true {
            try checkActive()
            let (outline, ready) = await offMain {
                let outline = WindowOutline.read(element)
                // At first a page's controls are listed but can't be pressed.
                let first = outline.items.first { $0.inPage && $0.isControl }?.element
                return (outline, outline.hasPage && first.map(Self.offersPress) != false)
            }
            if ready && outline.items.count == last || ContinuousClock.now >= end { return outline }
            last = outline.items.count
            try await pause(step)
        }
    }

    /// Reads the window until it has changed and then holds still. False when
    /// nothing changed in the time a step takes to show; where there is a web
    /// page, that is what counts, not the browser around it.
    private func settled(_ window: Window, from before: WindowOutline, patience: Duration = .seconds(5)) async throws
        -> (WindowOutline, Bool)
    {
        let started = ContinuousClock.now
        let pageOnly = before.hasPage
        var last = before.lines(pageOnly: pageOnly)
        var changed = false
        while true {
            try await pause(.milliseconds(200))
            let outline = try await read(window)
            let waited = ContinuousClock.now - started
            let lines = outline.lines(pageOnly: pageOnly)
            let same = lines == last
            if same && (changed || waited > .milliseconds(1500)) || waited > patience { return (outline, changed || !same) }
            changed = changed || !same
            last = lines
        }
    }

    /// The reply to a step: what it did, and what the window says now.
    private func shown(_ note: String, _ window: Window, _ outline: WindowOutline, _ text: String? = nil) -> JSON {
        var head = "Window: “\(Controller.clip(window.title, 120))” in \(window.name)"
        if !window.others.isEmpty {
            let titles = window.others.prefix(8).map { "“\(Controller.clip($0, 80))”" }
            head += "\nIts other windows: " + titles.joined(separator: ", ")
        }
        if Self.way(to: window.app) != nil, !outline.hasPage {
            head += "\n(Its page can't be read until the user has had this window in front. Stop and tell them that: "
                + "once they have looked at it, “continue the task” goes on.)"
        }
        return ["note": note, "window": head + "\n" + (text ?? Self.text(outline, of: window))]
    }

    private static func text(_ outline: WindowOutline, of window: Window, find: String? = nil) -> String {
        let isBrowser = Elements.isChromium(window.app.processIdentifier)
        return (isBrowser ? outline.pageFirst() : outline).text(find: find)
    }

    private func offMain<T>(_ work: @escaping () -> T) async -> T {
        await withCheckedContinuation { continuation in
            queue.async { continuation.resume(returning: work()) }
        }
    }

    private func pause(_ duration: Duration) async throws {
        let end = ContinuousClock.now + duration
        while ContinuousClock.now < end {
            try checkActive()
            try await Task.sleep(for: min(.milliseconds(200), end - ContinuousClock.now))
        }
        try checkActive()
    }

    // MARK: Asking

    private enum Reply { case yes, no, nothing }

    /// Shows what would happen on a card and waits for Do it or Stop. The card
    /// waits until nothing else of Groot's is on screen, and steps back
    /// whenever the user asks Groot something.
    private func ask(_ what: String) async throws -> Reply {
        var answer: Bool?
        let end = ContinuousClock.now + Self.answerWithin
        defer { if panel.isConfirming(what) { panel.endConfirm() } }
        while answer == nil, ContinuousClock.now < end {
            try checkActive()
            if !canAsk() {
                if panel.isConfirming(what) { panel.endConfirm() }
            } else if !panel.isVisible {
                panel.confirm(what, spoken: false) { [weak panel] approved in
                    answer = approved
                    panel?.endConfirm()
                }
            }
            try await Task.sleep(for: .milliseconds(200))
        }
        return answer.map { $0 ? .yes : .no } ?? .nothing
    }

    // MARK: The user's place

    /// The app the user is in while a step runs, and the one that may push in front of it.
    private struct Place {
        let user: NSRunningApplication
        let intruder: String
        let since: ContinuousClock.Instant
        let until: ContinuousClock.Instant
    }

    /// For `duration`, an app that comes forward because of a step goes back behind.
    private func keepPlace(from intruder: String?, for duration: Duration) {
        guard let intruder, let user = NSWorkspace.shared.frontmostApplication, user.bundleIdentifier != intruder else {
            place = nil
            return
        }
        let now = ContinuousClock.now
        place = Place(user: user, intruder: intruder, since: now, until: now + duration)
    }

    private func activated(_ app: NSRunningApplication?) {
        guard let place, let app else { return }
        let now = ContinuousClock.now
        guard now < place.until, app.bundleIdentifier == place.intruder, !Self.userSwitched(since: now - place.since)
        else {
            // They went somewhere themselves: that is their place now.
            if app.bundleIdentifier != place.user.bundleIdentifier { self.place = nil }
            return
        }
        Self.bringForward(place.user)
    }

    /// macOS doesn't let an app in the background activate another, so this
    /// goes through Accessibility.
    private static func bringForward(_ app: NSRunningApplication) {
        AXUIElementSetAttributeValue(
            AXUIElementCreateApplication(app.processIdentifier), kAXFrontmostAttribute as CFString, kCFBooleanTrue)
    }

    /// Whether the user changed apps, in the last `elapsed`: with a click, or
    /// just now by letting go of ⌘ after ⌘⇥.
    private static func userSwitched(since elapsed: Duration) -> Bool {
        let last = { (type: CGEventType) in
            CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: type)
        }
        return last(.leftMouseDown) * 1000 < Double(Controller.ms(elapsed)) || last(.flagsChanged) < 0.3
    }
}
