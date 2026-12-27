// Doing what the user asked on this Mac, one step at a time, while they watch.
//
// Groot's `computer` tool server sends each step (click, type, key, scroll,
// open an app or a site) to a small endpoint here: loopback only, with a fresh
// token written to helper.json, readable only by the user. Steps run only while
// the helper is waiting for an answer to a question it sent, Esc stops them for
// good, and ControlRules decides what is refused or needs the user's yes. A drag
// presses, moves and releases within one step, so the button is never left held.
//
// A task works in one app at a time: the one in front when the user asked, or
// the one Groot opened or last clicked. Before each step that app is brought to
// the front (to its desktop, if it is on another), because macOS drops clicks
// on windows of an app that isn't. Once the user has gone to another app, theirs
// stays in front instead, and Groot works behind it as far as it can
// (ControlBehind.swift). The user's own pointer is never moved.
// Every step waits until the screen has answered it (ControlScreen.swift), then
// answers with a screenshot of the display that app is on, without Groot's own
// windows or any off-limits app. With several displays, the model may look at
// another one or move the task's window to it.

import AppKit
import ApplicationServices
import Carbon.HIToolbox
import Network
import ScreenCaptureKit

typealias JSON = [String: Any]

@MainActor
final class Controller {
    private enum State { case idle, active, stopped }

    private var state = State.idle
    /// Where confirmations show, and what steps aside while a step runs.
    private let panel: Panel
    /// How screenshot pixels map to screen points; set by the latest screenshot.
    /// Kept across the questions of a conversation, so a follow-up can act on
    /// the screenshot the model last saw: clicks still check the window there
    /// hasn't moved or been covered since (`ControlWindow.locate`).
    private var geometry: Geometry? {
        didSet { geometryTaken = .now }
    }
    private var geometryTaken = ContinuousClock.now
    /// Older than this, a screenshot is no base for a new question's click.
    private static let geometryLifetime = Duration.seconds(120)
    /// The confirmation on screen, if any: Esc or a click or a spoken reply answers it.
    private var confirmation: Confirmation?
    /// The yes the user has already given, if it covers the next step.
    private var consent = Consent()
    /// Whether this step may have changed what is on the screen: not a click
    /// that found nothing to press or only put the cursor in a text field.
    private var changedScreen = true
    weak var voice: VoiceLink?
    private let pointer = ControlPointer()
    /// The app the task works in, kept in front while steps run.
    private var targetApp: NSRunningApplication? {
        didSet { chosenDisplay = nil }
    }
    /// A display the model asked to see; screenshots follow the task's app again
    /// once a step picks an app.
    private var chosenDisplay: CGDirectDisplayID?
    private let userPlace = UserPlace()
    /// The app the user was in when a step took the front from it, until they get it back.
    private var lent: NSRunningApplication?
    /// Whether a step of this task has needed an app in front yet.
    private var tookFront = false
    /// How long a step waits for the user to pause before it is given up.
    @TaskLocal private static var stepDeadline: ContinuousClock.Instant?
    private var lastOutline: (CGWindowID, WindowOutline)?
    private static let turnWithin = Duration.seconds(60)
    private(set) var didControl = false
    /// An armed conversation is on: apps keep the settings Groot turned on to
    /// see their pages (`Elements`) from one question to the next, so each
    /// question doesn't start from a cold, half-built tree. Put back when it ends.
    var inSession = false {
        didSet { if !inSession && state != .active { Elements.restore() } }
    }
    /// Keys, modifiers and a button a step left held, until a step or a stop lets go.
    private var held = HeldInputs()
    private let overlay = AnnotationOverlay()
    /// Where this step's time went, for the service's `groot perf`.
    private var settleTime = Duration.zero
    /// Whether this step ends the task: nobody looks at what the screen does after it.
    private var endsTask = false
    private var captureTime = Duration.zero

    /// Steps that answer with a note alone unless asked for the screen: they
    /// change nothing a screenshot would show (annotations are never in one).
    private static let observeless: Set<String> = ["windows", "focus", "review", "annotate", "release_all"]
    /// Steps that need no Accessibility: they only look, wait or draw on Groot's own overlay.
    private static let withoutAccessibility: Set<String> = ["screenshot", "zoom", "wait", "review", "annotate", "windows"]

    init(panel: Panel) {
        self.panel = panel
        // An app slow to answer (a huge web page) must not hold up the main
        // thread for the system's default 6 s: Esc and the buddy run there too.
        AXUIElementSetMessagingTimeout(AXUIElementCreateSystemWide(), 1.0)
    }

    /// A question was sent: steps may run until it is answered or stopped.
    /// `words` are what the user asked, and `deliberate` whether they surely
    /// said it to Groot (typed, held to talk, or by name).
    func begin(saying words: String, deliberate: Bool) {
        state = .active
        didControl = false
        if ContinuousClock.now - geometryTaken > Self.geometryLifetime { geometry = nil }
        confirmation?.resolve(.no)
        targetApp = Self.appInUse()
        tookFront = false
        userPlace.begin()
        heard(words, deliberate: deliberate)
        overlay.change { $0.endQuestion() }
    }

    /// Something else was said to the running task ("no, make it Monday",
    /// "submit it"): a yes from before no longer stands, unless this is one.
    func steered(saying words: String, deliberate: Bool) {
        if state == .active { heard(words, deliberate: deliberate) }
    }

    private func heard(_ words: String, deliberate: Bool) {
        consent.begin(
            saying: words, deliberate: deliberate, in: place(in: targetApp),
            field: { [targetApp] in targetApp.flatMap(Self.message) })
    }

    /// The question was answered: nothing stays held, annotations not asked
    /// to stay go, and apps get back the settings Groot changed for the task.
    func end() {
        state = .idle
        releaseHeld()
        pointer.hide()
        giveBackFront()
        userPlace.end()
        targetApp = nil
        ControlWindow.statusApp = nil
        // A card left from this question must not answer a later one.
        confirmation?.resolve(.no)
        consent.end()
        overlay.change { $0.endQuestion() }
        if !inSession { Elements.restore() }
    }

    /// The app is up: the pointer follows its setting from now on.
    func start() { pointer.start() }

    /// The buddy appeared there, or went (nil): with its setting on, the pointer does too.
    func buddyMoved(to place: BuddyPlace?) { pointer.buddy = place }

    /// Whether a confirmation is waiting for the user's answer.
    var isAsking: Bool { confirmation != nil }

    /// Esc: refuse every further step of this task, and answer a pending confirmation no.
    func stop() {
        if state == .active { state = .stopped }
        releaseHeld()
        pointer.hide()
        confirmation?.resolve(.no)
        consent.end()
    }

    /// The answer's text was typed into a field of `app`: a message there is
    /// one Groot wrote, as if a step had typed it.
    func filled(in app: pid_t) {
        consent.after("type", changed: true, typed: NSRunningApplication(processIdentifier: app).flatMap(draft))
    }

    /// What Groot has just typed in `app`, with all the field holds.
    private func draft(in app: NSRunningApplication) -> Draft? {
        guard let place = place(in: app), let text = Self.message(in: app), !text.isEmpty else { return nil }
        return Draft(place: place, text: text)
    }

    /// What the field with the cursor in `app` holds, if it could be a message:
    /// not a password or a search.
    private static func message(in app: NSRunningApplication) -> String? {
        guard let focus = AX.element(AXUIElementCreateApplication(app.processIdentifier), kAXFocusedUIElementAttribute),
            !isSecure(focus), AX.string(focus, kAXSubroleAttribute) != kAXSearchFieldSubrole
        else { return nil }
        return AX.string(focus, kAXValueAttribute)
    }

    /// Where in `app` a step lands: `window`, or the app's front one when that
    /// is not given or is only a menu or pop-up over it.
    private func place(in app: NSRunningApplication?, _ window: ControlWindow? = nil) -> Place? {
        guard let pid = app?.processIdentifier else { return nil }
        let found = window?.layer == 0 ? window : ControlWindow.visible().first { $0.pid == pid && $0.layer == 0 }
        return found.map { Place(app: pid, window: $0.id) }
    }

    func handle(_ command: JSON) async -> JSON {
        settleTime = .zero
        captureTime = .zero
        endsTask = command["until"] as? String == "change"
        changedScreen = true
        let started = ContinuousClock.now
        let action = command["action"] as? String ?? "?"
        var reply: JSON
        do {
            lastOutline = nil
            reply = try await Self.$stepDeadline.withValue(started + .seconds(90)) { try await respond(command) }
        } catch let answer as CardReply {
            // The words go apart from the note: they are the user's, not the screen's.
            reply = [
                "ok": false, "said": answer.said,
                "error": "Not done: the user answered the card with something else. Follow what they said.",
            ]
        } catch {
            reply = ["ok": false, "error": (error as? HelperError)?.description ?? "That step failed: \(error)"]
        }
        let worked = (reply["ok"] as? Bool) == true
        consent.after(
            action, changed: changedScreen, typed: worked && action == "type" ? targetApp.flatMap(draft) : nil)
        // Within a batch the front is kept: the next step may need it too.
        if held.isEmpty, !worked || command["observe"] as? Bool != false { giveBackFront() }
        let total = ContinuousClock.now - started
        // The step's kind and outcome only: its reason may name what is on screen.
        let outcome = worked ? "ok" : reply["said"] == nil ? "refused or failed" : "answered in words"
        HelperLog.info("step \(action) \(outcome) in \(Self.ms(total)) ms")
        reply["timing"] = [
            "act": Self.ms(total - settleTime - captureTime), "settle": Self.ms(settleTime),
            "capture": Self.ms(captureTime),
        ]
        return reply
    }

    private func respond(_ command: JSON) async throws -> JSON {
        if command["action"] as? String == "interrupt" {
            // The user stopped the task by voice: as Esc, the step under way
            // (a wait, a batch, a countdown) ends and no further step runs.
            stop()
            return ["ok": true, "note": "Stopped."]
        }
        try checkActive()
        didControl = true
        let action = command["action"] as? String ?? ""
        if action == "confirm" {
            return ["ok": true, "note": try await confirm(try Self.string(command, "text"))]
        }
        panel.stepAside()
        if action == "zoom" {
            let screen = try await zoom(command)
            try checkActive()
            return ["ok": true, "note": "Zoomed in: coordinates are now pixels of this picture.", "screen": screen]
        }
        if !Self.withoutAccessibility.contains(action) && !Permissions.accessibility {
            throw HelperError("Groot needs Accessibility to act on this Mac: grant it from Groot's menu.")
        }
        // Outside apps only the marker moves. Don't raise an app, send a hover
        // through it or wait for a screen change the marker can't cause.
        if action == "move", let geometry,
            let point = try geometry.markerPoint(at: Self.pixel(command), dragging: held.button != nil)
        {
            defer { pointer.hide() }
            try await showPointer(at: point)
            chosenDisplay = geometry.display
            if !pointer.stays { try await pause(seconds: 0.6) }
            var reply: JSON = ["ok": true, "note": "Moved Groot's pointer without sending input to an app."]
            if command["observe"] as? Bool != false { reply["screen"] = try await screenshot() }
            return reply
        }
        let before = targetApp
        let note = try await perform(action, command)
        try checkActive()
        // Asked for now, a page's tree is there by the time a next step needs it.
        if let app = targetApp { Elements.expose(app.processIdentifier) }
        guard (command["observe"] as? Bool) ?? !Self.observeless.contains(action) else {
            return ["ok": true, "note": note]
        }
        let isAway = userPlace.isAway(from: targetApp)
        if isAway, chosenDisplay == nil { return try await lookBehind(note) }
        // The step itself may have put another app in front (a link that opens
        // Zoom) or quit the task's app: carry on there instead of pulling the
        // old one back, which would undo the step.
        let front = Self.controllable(NSWorkspace.shared.frontmostApplication)
        if !isAway, targetApp === before, let front, front.processIdentifier != before?.processIdentifier,
            ["click", "key", "key_up", "mouse_up", "type", "drag"].contains(action) || before?.isTerminated == true
        {
            targetApp = front
        }
        if !isAway { try? await bringForward() }
        if action == "screenshot", command["controls"] as? Bool == true,
            Permissions.screenRecording, Permissions.accessibility,
            let front = Self.controllable(NSWorkspace.shared.frontmostApplication),
            front.processIdentifier == targetApp?.processIdentifier,
            let window = ControlWindow.visible().first(where: { $0.pid == front.processIdentifier && $0.layer == 0 }) {
            let labels = try await Elements.labels(in: window)
            try checkActive()
            if !labels.isEmpty, Self.inFront(front) {
                geometry = nil
                return ["ok": true, "note": "Visible controls: " + labels.joined(separator: " | ")]
            }
        }
        return ["ok": true, "note": note, "screen": try await screenshot()]
    }

    static func ms(_ duration: Duration) -> Int {
        let (seconds, attoseconds) = duration.components
        return max(0, Int(seconds) * 1000 + Int(attoseconds / 1_000_000_000_000_000))
    }

    private func checkActive() throws {
        if let deadline = Self.stepDeadline, ContinuousClock.now >= deadline { throw HelperError("The step timed out.") }
        switch state {
        case .idle: throw HelperError("Groot acts on this Mac only while answering a question from the helper.")
        case .stopped: throw HelperError("The user stopped the task with Esc. Stop and say so.")
        case .active: break
        }
    }

    private func perform(_ action: String, _ command: JSON) async throws -> String {
        if ["type", "key", "key_down"].contains(action) { try await bringForward() }
        switch action {
        case "screenshot":
            if let number = command["display"] as? NSNumber { try choose(display: number.intValue) }
            return ""
        case "wait":
            try await pause(seconds: min(60, max(0.5, try Self.number(command, "seconds"))))
            return "Waited."
        case "wait_for":
            let seconds = (command["seconds"] as? NSNumber)?.doubleValue ?? 10
            return try await waitFor(try Self.string(command, "element"), seconds: seconds)
        case "click":
            return try await click(command)
        case "move":
            return try await move(command)
        case "mouse_down":
            return try await mouseDown(command)
        case "mouse_up":
            return try await mouseUp(command)
        case "key_down":
            let modifiers = Set((command["modifiers"] as? [String]) ?? [])
            return try await keyDown(try Self.string(command, "key"), modifiers: modifiers)
        case "key_up":
            return try await keyUp(try Self.string(command, "key"))
        case "release_all":
            pointer.hide()
            return HeldInputs.releasedNote(releaseHeld())
        case "windows":
            return windowList()
        case "focus_window":
            return try await focusWindow(app: try Self.string(command, "app"), title: Self.optionalString(command, "title"))
        case "quit_app":
            return try await quitApp(try Self.string(command, "name"))
        case "focus":
            return try await focusInfo()
        case "review":
            let seconds = min(30, max(1, (command["seconds"] as? NSNumber)?.doubleValue ?? 5))
            return try await review(try Self.string(command, "text"), seconds: seconds)
        case "annotate":
            return try annotate(command)
        case "drag":
            return try await drag(command)
        case "type":
            if let field = Self.optionalString(command, "field") { try await focus(field: field) }
            return try await type(try Self.string(command, "text"))
        case "key":
            let modifiers = Set((command["modifiers"] as? [String]) ?? [])
            return try await press(try Self.string(command, "key"), modifiers: modifiers)
        case "scroll":
            return try await scroll(command)
        case "open_app":
            return try await openApp(try Self.string(command, "name"))
        case "open_url":
            return try await openURL(try Self.string(command, "url"), in: command["app"] as? String)
        case "move_window":
            return try await moveWindow(command)
        default:
            throw HelperError("Groot's helper doesn't know the step “\(action)”.")
        }
    }

    // MARK: Steps

    private func click(_ command: JSON) async throws -> String {
        if let hold = held.button {
            throw HelperError("The \(hold.button.rawValue) button is held: release it before clicking.")
        }
        let name = Self.optionalString(command, "element")
        // Without a position, the name must mean exactly one control.
        let pixel = command["x"] == nil && name != nil ? nil : try Self.pixel(command)
        let button = try MouseButton.named(command["button"])
        let clicks = min(3, max(1, Int(try Self.number(command, "clicks"))))
        let isPlain = button == .left && clicks == 1 && held.isEmpty && (command["modifiers"] as? [String] ?? []).isEmpty
        if isPlain, userPlace.isAway(from: targetApp), let note = try await pressBehind(at: pixel, named: name) {
            return note
        }
        let original: Target
        do {
            changedScreen = false
            original = try await aim(at: pixel, named: name)
            changedScreen = true
        } catch {
            // Not in any window: perhaps a menu's name in the menu bar.
            guard button == .left, clicks == 1 else { throw error }
            if let menu = try await menu(at: pixel, named: name) {
                changedScreen = true
                return try await open(menu)
            }
            guard let icon = try statusIcon(at: pixel, named: name) else { throw error }
            changedScreen = true
            return try await open(icon)
        }
        let decision =
            if pixel == nil, let name { ControlRules.click(original.spot, byName: name) } else {
                ControlRules.click(original.spot)
            }
        // Only after a confirmation is the target found again: at once, a
        // second search of a busy page (a playing video) only finds it moved.
        let asked = try await check(decision, in: original.app, original.window)
        changedScreen = !original.isField || decision != .allow
        if asked, button == .left, clicks == 1, let item = original.menuItem {
            // Answering closed the menu, but its item can still be chosen.
            guard MenuBar.title(item) == original.label else {
                throw HelperError("That menu has closed. Open it again.")
            }
            return try await choose(item)
        }
        // Held keys count too: "hold command" then clicks pick several items.
        let flags = KeyCodes.flags(Set((command["modifiers"] as? [String]) ?? [])).union(held.flags)
        defer { pointer.hide() }
        try await showPointer(at: original.point)
        // After the glide, which takes a moment: what the user said yes to must be there still.
        let target = asked ? try await verified(original, at: pixel, named: name) : original
        let window = target.window, point = target.point
        // An open menu tracks the real pointer and ignores posted clicks, but
        // its items take a press.
        if button == .left, clicks == 1, flags.isEmpty, let item = target.menuItem { return try await choose(item) }
        let watch = try await watching()
        // A posted click there may do nothing (closing a Zen window), but every
        // window's own buttons take a press.
        if button == .left, clicks == 1, flags.isEmpty, let control = WindowButtons.button(at: point, in: window) {
            guard MenuBar.press(control) else { throw HelperError("That window's button didn't respond.") }
            return try await settled(watch, "Clicked.")
        }
        try Self.post(clicks: clicks, button.down, button.up, at: point, in: window, flags: flags)
        let kind = button == .left ? "" : button == .right ? "Right-" : "Middle-"
        let times = ["", "Double-", "Triple-"][clicks - 1]
        let what = (times.isEmpty ? kind : times + kind.lowercased()) + "clicked"
        return try await settled(watch, (what.prefix(1).uppercased() + what.dropFirst()) + ".")
    }

    /// Presses a control of the task's window without taking the front from the
    /// user. Nil when only a click in front can do it: a menu, a field, or
    /// something Accessibility can't press or tell apart.
    private func pressBehind(at pixel: (x: Int, y: Int)?, named name: String?) async throws -> String? {
        guard let app = targetApp, let seen = WindowBehind.main(of: app) else { return nil }
        let point = try pixel.flatMap { try pointNow($0, in: seen.window) }
        if pixel != nil && point == nil { return nil }
        let before = await seen.read()
        guard let control = try seen.control(named: name, at: point, in: before), let element = control.element,
            await WindowBehind.offMain({ WindowBehind.offersPress(element) })
        else {
            if pixel == nil, let name, !before.says(name), MenuBar.statusIcon(named: name) == nil, MenuBar.item(named: name, of: app.processIdentifier) == nil {
                throw HelperError("There is no control named “\(name)” in \(seen.name)'s window.")
            }
            return nil
        }
        if try await check(seen.decision(on: control, as: name), in: app, seen.window) {
            // The window may have changed while the card was up.
            guard let now = try seen.control(named: name, at: point, in: await seen.read()), now.names == control.names,
                now.element.map({ CFEqual($0, element) }) == true
            else { throw HelperError("The target changed before Groot could act.") }
        }
        try checkActive()
        let user = NSWorkspace.shared.frontmostApplication, started = ContinuousClock.now
        let result = await WindowBehind.offMain {
            // An app that opens a dialog of its own answers late.
            AXUIElementSetMessagingTimeout(element, 0.3)
            return AXUIElementPerformAction(element, kAXPressAction as CFString)
        }
        // One that didn't answer in time is never pressed again: it may well have worked.
        guard result == .success || result == .cannotComplete else {
            throw HelperError("\(seen.name) didn't let Groot press “\(control.name)”.")
        }
        let changed = try await answered(seen, from: before)
        // Some apps come forward by themselves when they open something.
        if Self.inFront(app), let user, !UserPlace.switched(within: ContinuousClock.now - started) {
            userPlace.giveBack(to: user)
        }
        return "Clicked “\(control.name)”." + (changed ? "" : " The screen didn't change.")
    }

    /// Where `pixel` of the latest screenshot is in `window` now. Nil when it was in another.
    private func pointNow(_ pixel: (x: Int, y: Int), in window: ControlWindow) throws -> CGPoint? {
        guard let geometry else { return nil }
        let point = try geometry.point(x: pixel.x, y: pixel.y)
        guard let seen = geometry.windows.first(where: { $0.frame.contains(point) }), seen.id == window.id,
            seen.frame.size == window.frame.size
        else { return nil }
        return CGPoint(
            x: point.x + window.frame.minX - seen.frame.minX, y: point.y + window.frame.minY - seen.frame.minY)
    }

    /// Reads the window until it has changed and then holds still. False when
    /// nothing changed in the time a press takes to show.
    private func answered(_ seen: WindowBehind, from before: WindowOutline) async throws -> Bool {
        let started = ContinuousClock.now
        defer { settleTime += ContinuousClock.now - started }
        var last = before.lines, changed = false
        var end = started + .milliseconds(1500)
        while true {
            try await pause(seconds: 0.2)
            let outline = await seen.read()
            lastOutline = (seen.window.id, outline)
            let lines = outline.lines
            let same = lines == last
            if !same && !changed { end = min(end, ContinuousClock.now + .milliseconds(500)) }
            changed = changed || !same
            if changed && (same || endsTask) || ContinuousClock.now >= end { return changed }
            last = lines
        }
    }

    /// Shows Groot's pointer where a step is about to act (gliding there with
    /// "Always show Groot's pointer" on), then makes sure Esc wasn't pressed meanwhile.
    private func showPointer(at target: CGPoint) async throws {
        try await pointer.travel(to: target)
        try checkActive()
    }

    /// Chooses an item of a menu. Never retried: the press may have worked.
    private func choose(_ item: AXUIElement) async throws -> String {
        let watch = try await watching()
        guard MenuBar.press(item) else { throw HelperError("That menu has closed. Open it again.") }
        return try await settled(watch, "Chose the menu item.")
    }

    /// Opens a menu of the menu bar, for a next step to choose from.
    private func open(_ menu: (item: AXUIElement, app: NSRunningApplication)) async throws -> String {
        let watch = try await watching()
        let name = MenuBar.title(menu.item)
        guard try await MenuBar.open(menu.item, of: menu.app.processIdentifier) else {
            throw HelperError("The \(name) menu didn't open.")
        }
        return try await settled(watch, "Opened the \(name) menu.")
    }

    /// Opens what a status icon shows, without bringing its app to the front:
    /// that would close it again.
    private func open(_ icon: MenuBar.StatusIcon) async throws -> String {
        let watch = try await watching()
        ControlWindow.statusApp = icon.app.processIdentifier
        guard MenuBar.press(icon.element) else { throw HelperError("The \(icon.name) status icon didn't respond.") }
        return try await settled(watch, "Clicked the \(icon.name) status icon.", .opening)
    }

    /// The status icon a click means: at `pixel`, where no window is, or called `name`.
    private func statusIcon(at pixel: (x: Int, y: Int)?, named name: String?) throws -> MenuBar.StatusIcon? {
        if let pixel, let geometry {
            let seen = try geometry.point(x: pixel.x, y: pixel.y)
            guard !geometry.windows.contains(where: { $0.frame.contains(seen) }) else { return nil }
            if let icon = MenuBar.statusIcon(at: seen) { return icon }
        }
        return name.flatMap(MenuBar.statusIcon(named:))
    }

    /// The menu-bar menu a click means: at `pixel` of the screenshot, where no
    /// window is, or called `name`. It is the menu of the app Groot works in,
    /// which comes to the front first, as that is whose menus show.
    private func menu(at pixel: (x: Int, y: Int)?, named name: String?) async throws
        -> (item: AXUIElement, app: NSRunningApplication)?
    {
        var point: CGPoint?
        if let pixel {
            guard let geometry else { return nil }
            let seen = try geometry.point(x: pixel.x, y: pixel.y)
            guard !geometry.windows.contains(where: { $0.frame.contains(seen) }) else { return nil }
            point = seen
        }
        guard let app = targetApp ?? Self.appInUse(), !app.isTerminated else { return nil }
        targetApp = app
        try await bringForward()
        let pid = app.processIdentifier
        let item = point.flatMap { MenuBar.item(at: $0, of: pid) } ?? name.flatMap { MenuBar.item(named: $0, of: pid) }
        return item.map { ($0, app) }
    }

    private static func post(
        clicks: Int, _ down: NSEvent.EventType, _ up: NSEvent.EventType, at point: CGPoint, in window: ControlWindow,
        flags: CGEventFlags = []
    ) throws {
        for count in 1...clicks {
            let press = try window.mouse(down, at: point, clicks: count, flags: flags)
            let release = try window.mouse(up, at: point, clicks: count, flags: flags)
            window.post(press)
            window.post(release)
        }
    }

    /// Hovers at a point (menus that open on hover, tooltips), or, with a
    /// button held, drags it there.
    private func move(_ command: JSON) async throws -> String {
        let spot = try await target(at: try Self.pixel(command))
        if var hold = held.button {
            guard spot.window.id == hold.window.id else {
                throw HelperError("The held button is in another window: move within it, or release it first.")
            }
            try await showPointer(at: spot.point)
            let watch = try await watching()
            spot.window.post(try spot.window.mouse(hold.button.dragged, at: spot.point, flags: held.flags))
            hold.point = spot.point
            held.button = hold
            return try await settled(watch, "Moved the held \(hold.button.rawValue) button.")
        }
        defer { pointer.hide() }
        try await showPointer(at: spot.point)
        let watch = try await watching()
        spot.window.post(try spot.window.mouse(.mouseMoved, at: spot.point, flags: held.flags))
        return try await settled(watch, "Moved the pointer.")
    }

    /// Presses a button and keeps it down for later steps (move, mouse_up):
    /// checked like a click where it goes down.
    private func mouseDown(_ command: JSON) async throws -> String {
        if let hold = held.button {
            throw HelperError("The \(hold.button.rawValue) button is already held: release it first.")
        }
        let button = try MouseButton.named(command["button"])
        let pixel = try Self.pixel(command)
        let original = try await aim(at: pixel, named: nil)
        let asked = try await check(ControlRules.click(original.spot), in: original.app, original.window)
        let flags = KeyCodes.flags(Set((command["modifiers"] as? [String]) ?? [])).union(held.flags)
        // The pointer stays shown while the button is held, so the user sees where.
        try await showPointer(at: original.point)
        // As for a click: checked again once the pointer is there.
        let target = asked ? try await verified(original, at: pixel) : original
        let watch = try await watching()
        target.window.post(try target.window.mouse(button.down, at: target.point, flags: flags))
        held.button = HeldButton(button: button, window: target.window, point: target.point)
        return try await settled(watch, "Holding the \(button.rawValue) button.")
    }

    /// Lets go of the held button, where it is or at a new point in the same
    /// window; dropping onto a Delete or Trash-style control asks first.
    private func mouseUp(_ command: JSON) async throws -> String {
        guard var hold = held.button else { throw HelperError("No mouse button is held.") }
        if let name = command["button"] as? String, name != hold.button.rawValue {
            throw HelperError("The \(hold.button.rawValue) button is held, not the \(name) one.")
        }
        if command["x"] != nil {
            let end = try await target(at: try Self.pixel(command))
            guard end.window.id == hold.window.id else {
                throw HelperError("The held button is in another window: release it there.")
            }
            let start = Spot(label: nil, app: end.spot.app, bundleID: end.spot.bundleID)
            let decision = ControlRules.drag(from: start, to: end.spot)
            if decision != .allow {
                do {
                    try await check(decision, in: end.app, end.window)
                } catch {
                    // Said no: let go where it was, never on the control it named.
                    releaseHeld()
                    pointer.hide()
                    throw error
                }
            }
            end.window.post(try end.window.mouse(hold.button.dragged, at: end.point, flags: held.flags))
            hold = HeldButton(button: hold.button, window: end.window, point: end.point)
        }
        let watch = try await watching()
        hold.window.post(try hold.window.mouse(hold.button.up, at: hold.point, flags: held.flags))
        held.button = nil
        pointer.hide()
        return try await settled(watch, "Released the \(hold.button.rawValue) button.")
    }

    /// Clicks into the task app's field named `name`, so typing lands there.
    private func focus(field name: String) async throws {
        let (app, window) = try await frontWindow(to: "type in")
        let found = try await Elements.named(
            name, roles: Elements.fields, in: window, near: CGPoint(x: window.frame.midX, y: window.frame.midY))
        let target = try Target(at: found.center, window: window, app: app)
        try await check(ControlRules.click(target.spot), in: app, window)
        defer { pointer.hide() }
        try await showPointer(at: found.center)
        try Self.post(clicks: 1, .leftMouseDown, .leftMouseUp, at: found.center, in: window)
        // Ready once the field (or something inside it) has the keyboard.
        let element = AXUIElementCreateApplication(app.processIdentifier)
        for _ in 0..<10 {
            if let focused = AX.element(element, kAXFocusedUIElementAttribute), Self.within(focused, found.element) {
                return
            }
            try await Task.sleep(for: .milliseconds(30))
        }
    }

    /// Whether `element` is `ancestor` or inside it.
    private static func within(_ element: AXUIElement, _ ancestor: AXUIElement) -> Bool {
        var current: AXUIElement? = element
        for _ in 0..<5 {
            guard let found = current else { return false }
            if CFEqual(found, ancestor) { return true }
            current = AX.element(found, kAXParentAttribute)
        }
        return false
    }

    private func drag(_ command: JSON) async throws -> String {
        guard let pairs = command["points"] as? [[NSNumber]], pairs.count >= 2, pairs.allSatisfy({ $0.count == 2 })
        else { throw HelperError("A drag needs at least two [x, y] points.") }
        let pixels = pairs.map { (x: $0[0].intValue, y: $0[1].intValue) }
        let first = pixels[0], last = pixels[pixels.count - 1]
        let start = try await target(at: first), end = try await target(at: last)
        let asked = try await check(ControlRules.drag(from: start.spot, to: end.spot), in: end.app, end.window)
        let source = asked ? try await verified(start, at: first) : start
        if asked { _ = try await verified(end, at: last) }
        let window = source.window
        let current = ControlWindow.visible()
        let path = try pixels.map { pixel in
            guard let geometry, let spot = ControlWindow.locate(
                try geometry.point(x: pixel.x, y: pixel.y), captured: geometry.windows, current: current),
                spot.window == window
            else { throw HelperError("Groot can only drag within one window.") }
            return spot.point
        }
        let right = command["button"] as? String == "right"
        let down: NSEvent.EventType = right ? .rightMouseDown : .leftMouseDown
        let dragged: NSEvent.EventType = right ? .rightMouseDragged : .leftMouseDragged
        let up: NSEvent.EventType = right ? .rightMouseUp : .leftMouseUp
        let flags = KeyCodes.flags(Set((command["modifiers"] as? [String]) ?? [])).union(held.flags)
        let strokes = Self.interpolated(path)
        let duration = min(10, max(0.1, (command["duration"] as? NSNumber)?.doubleValue ?? 0.5))
        let pause = max(0.001, duration / Double(strokes.count))
        let origin = path[0]

        defer { pointer.hide() }
        try await showPointer(at: origin)
        let watch = try await watching()
        // Always have a matching release ready, even on cancellation or Esc.
        var release = try window.mouse(up, at: origin, flags: flags)
        do {
            window.post(try window.mouse(down, at: origin, flags: flags))
            defer { window.post(release) }
            for point in strokes.dropFirst() {
                try checkActive()
                let move = try window.mouse(dragged, at: point, flags: flags)
                release = try window.mouse(up, at: point, flags: flags)
                pointer.show(at: point)
                window.post(move)
                try await Task.sleep(for: .seconds(pause))
            }
        }
        return try await settled(watch, "Dragged.")
    }

    /// The path with a point at least every few screen points, so a stroke is
    /// continuous however far apart the model's points are.
    private static func interpolated(_ path: [CGPoint]) -> [CGPoint] {
        let spacing = 3.0
        var points = [path[0]]
        for (from, to) in zip(path, path.dropFirst()) {
            let steps = max(1, Int((hypot(to.x - from.x, to.y - from.y) / spacing).rounded(.up)))
            for step in 1...steps {
                let t = Double(step) / Double(steps)
                points.append(CGPoint(x: from.x + (to.x - from.x) * t, y: from.y + (to.y - from.y) * t))
            }
        }
        return points
    }

    private func type(_ text: String) async throws -> String {
        await awaitFocus()
        let app = try keyboardTarget(typing: true)
        let watch = try await watching()
        // Short runs of UTF-16, never splitting a character, typed as they are.
        var run: [UniChar] = []
        for character in text.replacingOccurrences(of: "\n", with: " ") {
            run += Array(String(character).utf16)
            if run.count >= 16 {
                try await typeRun(run, in: app)
                run = []
            }
        }
        if !run.isEmpty { try await typeRun(run, in: app) }
        let note = try await settled(watch, "Typed.")
        return [note, Self.typedCheck(text, in: app)].filter { !$0.isEmpty }.joined(separator: " ")
    }

    /// What the focused field holds now, so the model checks it before
    /// submitting: never for a password field, and nothing when the app
    /// doesn't say (a canvas, a terminal-like view).
    private static func typedCheck(_ text: String, in app: NSRunningApplication) -> String {
        guard let focus = AX.element(AXUIElementCreateApplication(app.processIdentifier), kAXFocusedUIElementAttribute),
            !isSecure(focus), let value = AX.string(focus, kAXValueAttribute)
        else { return "" }
        let typed = text.replacingOccurrences(of: "\n", with: " ")
        guard value.contains(typed) else { return "The field doesn't show the typed text: check before going on." }
        return "The field now reads: “\(clip(value, 200, fromEnd: true))”."
    }

    private static func isSecure(_ element: AXUIElement) -> Bool {
        AX.string(element, kAXRoleAttribute) == "AXSecureTextField"
            || AX.string(element, kAXSubroleAttribute) == kAXSecureTextFieldSubrole
    }

    /// At most `limit` characters on one line, with line breaks shown as ⏎.
    nonisolated static func clip(_ text: String, _ limit: Int, fromEnd: Bool = false) -> String {
        let line = text.replacingOccurrences(of: "\r\n", with: "⏎").replacingOccurrences(of: "\n", with: "⏎")
            .replacingOccurrences(of: "\r", with: "⏎")
        guard line.count > limit else { return line }
        return fromEnd ? "…" + line.suffix(limit) : line.prefix(limit) + "…"
    }

    private func typeRun(_ units: [UniChar], in app: NSRunningApplication) async throws {
        try checkActive()
        guard try keyboardTarget(typing: true) == app else { throw HelperError("The typing target changed.") }
        for keyDown in [true, false] {
            let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: keyDown)
            event?.flags = []
            event?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
            event?.postToPid(app.processIdentifier)
        }
        try await Task.sleep(for: .milliseconds(15))
    }

    private func press(_ key: String, modifiers: Set<String>) async throws -> String {
        guard let code = KeyCodes.code[key] else { throw HelperError("Groot can't press “\(key)”.") }
        let app = try keyboardTarget(typing: false)
        // Held modifiers are part of the shortcut: a held command and a q quit.
        let modifiers = modifiers.union(held.modifierSet)
        try await check(
            ControlRules.key(
                key, modifiers: modifiers, app: app.localizedName ?? "that app",
                bundleID: app.bundleIdentifier ?? ""), in: app)
        let flags = KeyCodes.flags(modifiers)
        try await bringForward()
        guard try keyboardTarget(typing: false) == app else { throw HelperError("The keyboard target changed.") }
        let watch = try await watching()
        for keyDown in [true, false] {
            let event = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(code), keyDown: keyDown)
            event?.flags = flags
            event?.postToPid(app.processIdentifier)
        }
        return try await settled(watch, "Pressed \((modifiers.sorted() + [key]).joined(separator: "+")).")
    }

    /// Presses a key or a modifier and keeps it down for later steps: a held
    /// modifier joins every later key and click until it is let go.
    private func keyDown(_ key: String, modifiers: Set<String>) async throws -> String {
        let isModifier = HeldInputs.isModifier(key)
        guard let code = isModifier ? KeyCodes.modifier[key] : KeyCodes.code[key] else {
            throw HelperError("Groot can't hold “\(key)”.")
        }
        let app = try keyboardTarget(typing: false)
        try await check(
            ControlRules.key(
                key, modifiers: modifiers.union(held.modifierSet), app: app.localizedName ?? "that app",
                bundleID: app.bundleIdentifier ?? ""), in: app)
        try await bringForward()
        guard try keyboardTarget(typing: false) == app else { throw HelperError("The keyboard target changed.") }
        try held.press(key, in: app.processIdentifier)
        let watch = try await watching()
        let event = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(code), keyDown: true)
        if isModifier {
            event?.type = .flagsChanged
            event?.flags = held.flags
        } else {
            event?.flags = held.flags.union(KeyCodes.flags(modifiers))
        }
        event?.postToPid(app.processIdentifier)
        return try await settled(watch, "Holding \(key).")
    }

    private func keyUp(_ key: String) async throws -> String {
        let released = try held.release(key)
        let watch = try await watching()
        Self.postRelease(of: released, flags: held.flags)
        return try await settled(watch, "Released \(key).")
    }

    /// Lets go of everything held, in reverse order, each to where it went.
    /// Safe at any time, including Esc in the middle of a step.
    @discardableResult
    private func releaseHeld() -> HeldInputs {
        let all = held.takeAll()
        let order = all.releaseOrder
        var flags = all.flags
        if let hold = order.button, let up = try? hold.window.mouse(hold.button.up, at: hold.point, flags: flags) {
            hold.window.post(up)
        }
        for key in order.keys { Self.postRelease(of: key, flags: flags) }
        for key in order.modifiers {
            flags.remove(KeyCodes.flags([key.name]))
            Self.postRelease(of: key, flags: flags)
        }
        return all
    }

    /// The key-up for a held key; `flags` are the modifiers still held after it.
    private static func postRelease(of key: HeldKey, flags: CGEventFlags) {
        let isModifier = HeldInputs.isModifier(key.name)
        guard let code = isModifier ? KeyCodes.modifier[key.name] : KeyCodes.code[key.name] else { return }
        let event = CGEvent(keyboardEventSource: nil, virtualKey: CGKeyCode(code), keyDown: false)
        if isModifier { event?.type = .flagsChanged }
        event?.flags = flags
        event?.postToPid(key.pid)
    }

    /// Waits, looking every tenth of a second whether the user stopped the task.
    private func pause(seconds: Double) async throws {
        let end = ContinuousClock.now + .seconds(seconds)
        while ContinuousClock.now < end {
            try checkActive()
            try await Task.sleep(for: min(.milliseconds(100), end - ContinuousClock.now))
        }
        try checkActive()
    }

    /// Waits until a control named `name` is in the task app's front window:
    /// as soon as the page is ready, not after a guessed time.
    private func waitFor(_ name: String, seconds: Double) async throws -> String {
        let limit = min(30, max(0.5, seconds))
        let end = ContinuousClock.now + .seconds(limit)
        let clock = ContinuousClock()
        let started = clock.now
        defer { settleTime += clock.now - started }
        while true {
            try checkActive()
            if userPlace.isAway(from: targetApp), let app = targetApp, let seen = WindowBehind.main(of: app) {
                if await seen.read().says(name) { return "“\(name)” is there." }
                // Reading a whole window costs its app something.
                try await pause(seconds: 0.5)
            }
            let app = targetApp.flatMap { $0.isTerminated ? nil : $0 }
                ?? Self.controllable(NSWorkspace.shared.frontmostApplication)
            if let app,
                let window = ControlWindow.visible().first(where: { $0.pid == app.processIdentifier && $0.layer == 0 }),
                (try? await Elements.named(
                    name, roles: Elements.clickable, in: window,
                    near: CGPoint(x: window.frame.midX, y: window.frame.midY))) != nil
            {
                return "“\(name)” is there."
            }
            guard ContinuousClock.now < end else {
                throw HelperError("“\(name)” didn't appear within \(Int(limit.rounded())) s. Look at the screen.")
            }
            try await Task.sleep(for: .milliseconds(100))
        }
    }

    /// Every app window on every display and desktop, numbered, so the model
    /// can find one that isn't in front and bring it back with focus_window.
    private func windowList() -> String {
        let listing = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] ?? []
        let displays = Display.all()
        let titled = Permissions.screenRecording
        var lines: [String] = []
        var apps = Set<pid_t>()
        var listed = Set<pid_t>()
        for info in listing where lines.count < 40 {
            guard (info[kCGWindowLayer as String] as? Int) == 0,
                let pid = info[kCGWindowOwnerPID as String] as? pid_t, pid != getpid(),
                let app = NSRunningApplication(processIdentifier: pid), app.activationPolicy == .regular,
                ControlRules.app(app.bundleIdentifier ?? "") == .allow,
                let bounds = info[kCGWindowBounds as String] as? NSDictionary,
                let frame = CGRect(dictionaryRepresentation: bounds), frame.width >= 50, frame.height >= 50,
                ControlWindow.isSeen(info)
            else { continue }
            let title = info[kCGWindowName as String] as? String ?? ""
            let onScreen = info[kCGWindowIsOnscreen as String] as? Bool ?? false
            // Titles come only with Screen Recording; untitled ones that don't
            // show are then an app's helpers. Without it, one line per app.
            if titled ? title.isEmpty && !onScreen : !apps.insert(pid).inserted { continue }
            listed.insert(pid)
            let display = Display.most(of: frame, in: displays).map { "display \($0.number)" } ?? "off screen"
            let place = onScreen ? "\(display), this desktop" : "\(display), another desktop or minimized"
            let name = app.localizedName ?? "An app"
            lines.append(
                "\(lines.count + 1). \(name)" + (title.isEmpty ? "" : " — “\(Self.clip(title, 80))”") + " — \(place)")
        }
        let others = NSWorkspace.shared.runningApplications.filter {
            $0.activationPolicy == .regular && !listed.contains($0.processIdentifier) && Self.controllable($0) != nil
        }.compactMap(\.localizedName)
        if !others.isEmpty { lines.append("Open, with no window to list: \(others.joined(separator: ", ")).") }
        let icons = MenuBar.statusIcons().prefix(40).map { icon in
            icon.name + (icon.text.isEmpty || icon.text == icon.name ? "" : " — “\(Self.clip(icon.text, 80))”")
        }
        if !icons.isEmpty { lines.append("Status icons in the menu bar: \(icons.joined(separator: ", ")).") }
        guard !lines.isEmpty else { return "No app windows are open." }
        return (titled ? "" : "Window titles need Screen Recording, so these are apps only.\n")
            + lines.joined(separator: "\n")
    }

    /// Brings an app's window to the front, wherever it is: unminimized,
    /// raised, and its desktop switched to. It becomes the task's app.
    private func focusWindow(app name: String, title: String?) async throws -> String {
        let (app, _, watch) = try await bringWindowForward(app: name, title: title)
        return try await settled(watch, "Brought \(app.localizedName ?? name) to the front.")
    }

    private func bringWindowForward(app name: String, title: String?) async throws
        -> (NSRunningApplication, AXUIElement?, ScreenWatch?)
    {
        let wanted = name.lowercased().trimmingCharacters(in: .whitespaces)
        let running = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        guard
            let app = running.first(where: { $0.localizedName?.lowercased() == wanted })
                ?? running.first(where: { $0.localizedName?.lowercased().contains(wanted) == true })
        else { throw HelperError("\(name) isn't running. Open it with open_app.") }
        if case .refuse(let reason) = ControlRules.app(app.bundleIdentifier ?? "") { throw HelperError(reason) }
        let appName = app.localizedName ?? name
        let pid = app.processIdentifier
        let titled = { (window: AXUIElement) in
            title.map { MenuNames.isWindow(AX.string(window, kAXTitleAttribute) ?? "", called: $0) } ?? true
        }
        // Accessibility lists the windows of this desktop, the others only by title.
        let here = Self.windows(of: pid).first(where: titled)
        let elsewhere = Self.titledWindows(of: pid).filter { window in
            title.map { MenuNames.isWindow(window.title, called: $0) } ?? true
        }
        guard title == nil || here != nil || !elsewhere.isEmpty else {
            throw HelperError("\(appName) has no window titled like “\(title ?? "")”.")
        }
        try await takeTurn(toOpen: true)
        let watch = try await watching(everyDisplay: true)
        if let here { Self.show(here) }
        // Kept even when it fails: a key meant for this app must not reach the one before it.
        targetApp = app
        try await bringForward()
        if Self.isWindowless(pid) { throw HelperError(Self.windowless(appName)) }
        // Activating an app can itself switch to the requested full-screen Space.
        var selected = here ?? Self.windows(of: pid).first(where: titled)
        if title == nil ? !Self.hasWindowShowing(pid) : selected == nil {
            guard try await showFromElsewhere(elsewhere, of: pid) else {
                throw HelperError("Groot couldn't bring that \(appName) window to the front.")
            }
            selected = Self.windows(of: pid).first(where: titled)
        }
        return (app, selected, watch)
    }

    private static func isWindowless(_ pid: pid_t) -> Bool {
        !hasWindowShowing(pid) && windows(of: pid).isEmpty && titledWindows(of: pid).isEmpty
    }

    private static func windowless(_ name: String) -> String {
        "\(name) is running but shows no window to bring to the front. open_app asks it for one, and quit_app "
            + "quits it as it is."
    }

    /// Asks an app to quit, as its own Quit does, in front or not and with a
    /// window or without. Never forced: it may ask about unsaved work, or refuse.
    private func quitApp(_ name: String) async throws -> String {
        let running = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        let found: String
        switch AppNames.match(name, among: running.compactMap(\.localizedName)) {
        case .one(let match): found = match
        case .several(let names):
            throw HelperError("Several open apps match “\(name)”: \(names.prefix(8).joined(separator: ", ")). Nothing was quit.")
        case .none: throw HelperError("\(name) isn't running.")
        }
        let apps = running.filter { $0.localizedName == found }
        for app in apps {
            if case .refuse(let reason) = ControlRules.quit(app.bundleIdentifier ?? "") { throw HelperError(reason) }
        }
        for app in apps { app.terminate() }
        let end = ContinuousClock.now + .seconds(5)
        while let open = apps.first(where: { !$0.isTerminated }) {
            try checkActive()
            guard ContinuousClock.now < end else {
                // What it asks has to be seen, and answered there.
                targetApp = open
                throw HelperError("\(found) hasn't quit: it may be asking about unsaved work. Look at the screen.")
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        // Its windows fade out, and the next app comes forward.
        try await pause(seconds: 0.3)
        return "Quit \(found)."
    }

    /// The app's windows on the desktop that is showing, its main one first.
    private static func windows(of pid: pid_t) -> [AXUIElement] {
        let element = AXUIElementCreateApplication(pid)
        let main = AX.element(element, kAXMainWindowAttribute).map { [$0] } ?? []
        return main + (AX.value(element, kAXWindowsAttribute) as? [AXUIElement] ?? [])
    }

    /// Every titled window of an app, on any desktop. Empty without Screen Recording.
    private static func titledWindows(of pid: pid_t) -> [(id: CGWindowID, title: String)] {
        let listing = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID)
            as? [[String: Any]] ?? []
        return listing.compactMap { info in
            guard info[kCGWindowOwnerPID as String] as? pid_t == pid, info[kCGWindowLayer as String] as? Int == 0,
                let id = info[kCGWindowNumber as String] as? CGWindowID,
                let title = info[kCGWindowName as String] as? String, !title.isEmpty
            else { return nil }
            return (id, title)
        }
    }

    private static func hasWindowShowing(_ pid: pid_t) -> Bool {
        ControlWindow.visible().contains { $0.pid == pid && $0.layer == 0 }
    }

    /// Unminimizes a window and puts it on top of its app's others.
    private static func show(_ window: AXUIElement) {
        if (AX.value(window, kAXMinimizedAttribute) as? Bool) == true {
            AXUIElementSetAttributeValue(window, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
        }
        AXUIElementSetAttributeValue(window, kAXMainAttribute as CFString, kCFBooleanTrue)
        AXUIElementPerformAction(window, kAXRaiseAction as CFString)
    }

    /// Brings one of `windows`, which Accessibility doesn't list, onto the
    /// screen from its desktop. The app must be in front already.
    private func showFromElsewhere(_ windows: [(id: CGWindowID, title: String)], of pid: pid_t) async throws -> Bool {
        for window in windows where MenuBar.chooseWindow(window.title, of: pid) {
            let wanted = Set(windows.filter { $0.title == window.title }.map(\.id))
            for _ in 0..<40 {
                try checkActive()
                try await Task.sleep(for: .milliseconds(50))
                guard ControlWindow.visible().contains(where: { wanted.contains($0.id) }) else { continue }
                // The desktops slide, which has no signal to wait on and swallows clicks.
                try await Task.sleep(for: .milliseconds(250))
                return true
            }
        }
        return false
    }

    /// Makes sure an app just opened shows a window, when it has one: from the
    /// Dock, or from another desktop. False when nothing of it shows.
    private func surface(_ app: NSRunningApplication) async throws -> Bool {
        let pid = app.processIdentifier
        if Self.hasWindowShowing(pid) { return true }
        if let window = Self.windows(of: pid).first {
            Self.show(window)
            for _ in 0..<20 {
                if Self.hasWindowShowing(pid) { return true }
                try await Task.sleep(for: .milliseconds(50))
            }
        }
        return try await showFromElsewhere(Self.titledWindows(of: pid), of: pid)
    }

    /// Where the keyboard is in the task's app: which field, what it says and
    /// what is selected, so the model can check before typing or submitting.
    private func focusInfo() async throws -> String {
        await awaitFocus()
        guard
            let app = targetApp.flatMap({ $0.isTerminated ? nil : $0 })
                ?? Self.controllable(NSWorkspace.shared.frontmostApplication)
        else { throw HelperError("No app Groot may use is in front.") }
        if case .refuse(let reason) = ControlRules.app(app.bundleIdentifier ?? "") { throw HelperError(reason) }
        let element = AXUIElementCreateApplication(app.processIdentifier)
        var parts = ["App: \(app.localizedName ?? "unknown")" + (Self.inFront(app) ? "." : " (not in front).")]
        if let window = AX.element(element, kAXFocusedWindowAttribute),
            let title = AX.string(window, kAXTitleAttribute), !title.isEmpty
        {
            parts.append("Window: “\(Self.clip(title, 120))”.")
        }
        guard let focus = AX.element(element, kAXFocusedUIElementAttribute) else {
            parts.append("Nothing has the keyboard.")
            return parts.joined(separator: " ")
        }
        if Self.isSecure(focus) {
            parts.append("Focus: a password field.")
            return parts.joined(separator: " ")
        }
        parts.append("Focus: \(AX.string(focus, kAXRoleAttribute) ?? "unknown").")
        if let label = [kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute]
            .lazy.compactMap({ AX.string(focus, $0) }).first(where: { !$0.isEmpty })
        {
            parts.append("Label: “\(Self.clip(label, 120))”.")
        }
        if let value = AX.string(focus, kAXValueAttribute) { parts.append("Value: “\(Self.clip(value, 300))”.") }
        if let selected = AX.string(focus, kAXSelectedTextAttribute), !selected.isEmpty {
            parts.append("Selected: “\(Self.clip(selected, 300))”.")
        }
        return parts.joined(separator: " ")
    }

    private static func inFront(_ app: NSRunningApplication) -> Bool {
        NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier
    }

    /// A timed review: Groot says what it is about to do and goes ahead after
    /// `seconds` unless the user stops it. Never a stand-in for ControlRules'
    /// confirmations, which still ask when the step itself runs.
    private func review(_ what: String, seconds: Double) async throws -> String {
        let answer = await ask(what, for: Commit(card: what), review: seconds)
        try checkActive()
        // No objection is no yes: it leaves what they said before as it was.
        if answer != .yes { consent.end() }
        switch answer {
        case .yes: return "No objection: go ahead."
        case .no: return "The user stopped it: don't do it and say so."
        case .said(let words): throw CardReply(said: words)
        }
    }

    /// The model asks before a step that commits to something. A yes covers
    /// that step, so its own check doesn't ask again; and when the user's own
    /// words already told Groot to do it, nothing is asked at all.
    private func confirm(_ what: String) async throws -> String {
        let commit = Commit(card: what), place = place(in: targetApp)
        if consent.covers(commit, in: place) { return "The user already told you to: go ahead." }
        let answer = await ask(what, for: commit)
        try checkActive()
        consent.answered(answer, to: commit, in: place)
        switch answer {
        case .yes: return "The user said yes: go ahead."
        case .no: return "The user said no: stop and tell them."
        case .said(let words): throw CardReply(said: words)
        }
    }

    /// Draws or edits annotations on Groot's overlay, in pixels of the latest screenshot.
    private func annotate(_ command: JSON) throws -> String {
        let ids = (command["ids"] as? [String]) ?? []
        let named = ids.joined(separator: ", ")
        func latest() throws -> Geometry {
            guard let geometry else {
                throw HelperError("Take a screenshot first: annotations go at pixels of the latest one.")
            }
            return geometry
        }
        switch try Self.string(command, "op") {
        case "draw":
            let geometry = try latest()
            let shapes = Annotation.Shape.allCases.map(\.rawValue).joined(separator: ", ")
            guard let shape = Annotation.Shape(rawValue: try Self.string(command, "shape")) else {
                throw HelperError("“shape” must be one of \(shapes).")
            }
            guard let pairs = command["points"] as? [[NSNumber]], !pairs.isEmpty, pairs.count <= 2000,
                pairs.allSatisfy({ $0.count == 2 })
            else { throw HelperError("“points” must be [x, y] pairs.") }
            let points = try pairs.map { try geometry.point(x: $0[0].intValue, y: $0[1].intValue) }
            let style = AnnotationStore.Style(
                text: Self.optionalString(command, "text"), color: Self.optionalString(command, "color") ?? "red",
                background: Self.optionalString(command, "background"),
                width: (command["width"] as? NSNumber)?.doubleValue, keep: command["keep"] as? Bool ?? false,
                seconds: (command["seconds"] as? NSNumber)?.doubleValue)
            let id = try overlay.change { try $0.draw(shape, points: points, style: style, now: Date()) }
            return "Drew \(id)."
        case "select":
            try overlay.change { try $0.select(ids) }
            return "Selected \(named)."
        case "move":
            let scale = try latest().pointsPerPixel
            let dx = try Self.number(command, "dx") * scale, dy = try Self.number(command, "dy") * scale
            try overlay.change { try $0.move(ids, dx: dx, dy: dy) }
            return "Moved \(named)."
        case "resize":
            let factor = try Self.number(command, "scale")
            try overlay.change { try $0.resize(ids, scale: factor) }
            return "Resized \(named)."
        case "copy":
            try overlay.change { try $0.copy(ids) }
            return "Copied \(named)."
        case "paste":
            let scale = try latest().pointsPerPixel
            let dx = ((command["dx"] as? NSNumber)?.doubleValue ?? 20) * scale
            let dy = ((command["dy"] as? NSNumber)?.doubleValue ?? 20) * scale
            let pasted = try overlay.change { try $0.paste(dx: dx, dy: dy) }
            return "Pasted \(pasted.joined(separator: ", "))."
        case "erase":
            try overlay.change { try $0.erase(ids) }
            return "Erased \(named)."
        case "clear":
            overlay.change { $0.clear() }
            return "Cleared every annotation."
        case "list":
            return overlay.store.listing { point in
                guard let geometry else { return "(\(Int(point.x)), \(Int(point.y)) points)" }
                let pixel = geometry.pixel(of: point)
                return "(\(pixel.x), \(pixel.y))"
            }
        default:
            throw HelperError("“op” must be draw, select, move, resize, copy, paste, erase, clear or list.")
        }
    }

    private func scroll(_ command: JSON) async throws -> String {
        let window: ControlWindow, point: CGPoint
        if command["x"] == nil {
            // The middle of the front window, so "scroll down" needs no screenshot first.
            window = try await frontWindow(to: "scroll").window
            point = CGPoint(x: window.frame.midX, y: window.frame.midY)
        } else {
            let target = try await target(at: try Self.pixel(command))
            (window, point) = (target.window, target.point)
        }
        let amount = Int32(min(25, max(1, try Self.number(command, "amount"))))
        let (vertical, horizontal): (Int32, Int32) =
            switch command["direction"] as? String {
            case "up": (amount, 0)
            case "left": (0, amount)
            case "right": (0, -amount)
            default: (-amount, 0)
            }
        defer { pointer.hide() }
        try await showPointer(at: point)
        let watch = try await watching()
        window.post(try window.wheel(at: point, vertical: vertical, horizontal: horizontal, flags: held.flags))
        return try await settled(watch, "Scrolled.")
    }

    private func openApp(_ name: String) async throws -> String {
        let url = try Apps.find(name)
        // Already in front: nothing has to launch or draw, so no long wait.
        let front = NSWorkspace.shared.frontmostApplication?.bundleURL?.standardizedFileURL == url.standardizedFileURL
        if !front { try await takeTurn(toOpen: true) }
        let watch = try await watching(everyDisplay: true)
        let app = try await NSWorkspace.shared.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration())
        if !front && Self.inFront(app) { tookFront = true }
        targetApp = app
        let named = url.deletingPathExtension().lastPathComponent
        let note = front ? "\(named) is already in front." : try await settled(watch, "Opened \(named).", .opening)
        // An app that was running may have its windows in the Dock or on
        // another desktop: the screen would then show something else.
        guard Permissions.accessibility, !(try await surface(app)) else { return note }
        return "\(note) It shows no window yet: what is on the screen is not \(named)."
    }

    private func openURL(_ address: String, in appName: String?) async throws -> String {
        guard let url = URL(string: address), ["http", "https"].contains(url.scheme?.lowercased() ?? "") else {
            throw HelperError("Groot opens only http and https addresses.")
        }
        let browser: URL
        if let appName, !appName.trimmingCharacters(in: .whitespaces).isEmpty {
            browser = try Apps.find(appName)
        } else if let handler = NSWorkspace.shared.urlForApplication(toOpen: url) {
            browser = handler
        } else {
            throw HelperError("No browser would open that address.")
        }
        if case .refuse(let reason) = ControlRules.app(Bundle(url: browser)?.bundleIdentifier ?? "") {
            throw HelperError(reason)
        }
        let previous = NSWorkspace.shared.frontmostApplication
        try await takeTurn(toOpen: true)
        let watch = try await watching(everyDisplay: true)
        let app = try await NSWorkspace.shared.open(
            [url], withApplicationAt: browser, configuration: NSWorkspace.OpenConfiguration())
        if previous?.processIdentifier != app.processIdentifier && Self.inFront(app) { tookFront = true }
        targetApp = app
        return try await settled(watch, "Opened the address.", .opening)
    }

    private func moveWindow(_ command: JSON) async throws -> String {
        let displays = Display.all()
        guard displays.count > 1 else { throw HelperError("This Mac has only one display.") }
        let requestedDisplay: Display?
        switch command["display"] {
        case let number as NSNumber:
            guard let found = displays.first(where: { $0.number == number.intValue }) else {
                throw HelperError("There is no display \(number.intValue): this Mac has \(displays.count).")
            }
            requestedDisplay = found
        case "next" as String:
            requestedDisplay = nil
        default:
            throw HelperError("“display” must be a display number or \"next\".")
        }

        let title = Self.optionalString(command, "title")
        let app: NSRunningApplication
        let selected: AXUIElement?
        let watch: ScreenWatch?
        if let requested = Self.optionalString(command, "app") {
            (app, selected, watch) = try await bringWindowForward(app: requested, title: title)
        } else {
            guard command["app"] == nil, title == nil, let targetApp, !targetApp.isTerminated else {
                throw HelperError("There is no app window to move. Give the app name.")
            }
            app = targetApp
            try await bringForward()
            let element = AXUIElementCreateApplication(app.processIdentifier)
            selected = AX.element(element, kAXFocusedWindowAttribute) ?? AX.element(element, kAXMainWindowAttribute)
            watch = try await watching(everyDisplay: true)
        }
        let name = app.localizedName ?? "That app"
        guard let window = selected, let frame = AX.frame(window) else {
            throw HelperError("\(name) has no matching window to move.")
        }
        let current = Display.most(of: frame, in: displays)
        let destination = requestedDisplay ?? displays[(current?.number ?? 0) % displays.count]
        if destination == current {
            throw HelperError("\(name) is already on display \(destination.number) (\(destination.name)).")
        }
        let fullScreen = AX.value(window, "AXFullScreen") as? Bool == true
        try await WindowMove.perform(fullScreen: fullScreen) { enabled in
            try await setFullScreen(enabled, on: window)
        } move: {
            try checkActive()
            guard let restored = AX.frame(window) else { throw HelperError("The window disappeared.") }
            try placeWindow(window, size: restored.size, on: destination)
            for _ in 0..<30 {
                try checkActive()
                if let moved = AX.frame(window), Display.most(of: moved, in: displays) == destination { return }
                try await Task.sleep(for: .milliseconds(50))
            }
            throw HelperError("\(name)'s window didn't move.")
        }
        guard let moved = AX.frame(window), Display.most(of: moved, in: Display.all())?.id == destination.id else {
            throw HelperError("\(name)'s window didn't stay on display \(destination.number).")
        }
        return try await settled(watch, "Moved \(name) to display \(destination.number) (\(destination.name)).")
    }

    private func setFullScreen(_ enabled: Bool, on window: AXUIElement) async throws {
        try checkActive()
        let failure = HelperError("Groot couldn't \(enabled ? "restore" : "exit") full screen.")
        let value = enabled as CFBoolean
        guard AXUIElementSetAttributeValue(window, "AXFullScreen" as CFString, value) == .success else {
            throw failure
        }
        // AXFullScreen can flip before the Space animation and frame changes finish.
        var previous: CGRect?
        var stable = 0
        for attempt in 1...80 {
            try await Task.sleep(for: .milliseconds(50))
            try checkActive()
            let frame = AX.frame(window)
            if AX.value(window, "AXFullScreen") as? Bool == enabled, frame != nil, frame == previous {
                stable += 1
                if attempt >= 12, stable >= 4 { return }
            } else {
                stable = 0
            }
            previous = frame
        }
        throw failure
    }

    private func placeWindow(_ window: AXUIElement, size original: CGSize, on destination: Display) throws {
        let place = destination.placement(for: original)
        var origin = place.origin, size = place.size
        guard let position = AXValueCreate(.cgPoint, &origin), let extent = AXValueCreate(.cgSize, &size),
            AXUIElementSetAttributeValue(window, kAXPositionAttribute as CFString, position) == .success
        else { throw HelperError("Groot couldn't move the window.") }
        if size != original {
            AXUIElementSetAttributeValue(window, kAXSizeAttribute as CFString, extent)
            AXUIElementSetAttributeValue(window, kAXPositionAttribute as CFString, position)
        }
    }

    // MARK: Seeing

    /// The display the task's app is on (else the one with the user's pointer)
    /// as a JPEG no larger than the screen captures Groot sends, without
    /// Groot's own windows or any off-limits app.
    private func screenshot() async throws -> JSON {
        guard Permissions.screenRecording else {
            throw HelperError("Groot needs Screen Recording to see the screen: grant it from Groot's menu.")
        }
        let clock = ContinuousClock()
        let started = clock.now
        defer { captureTime += clock.now - started }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let windows = ControlWindow.visible()
        let displays = Display.all()
        guard let shown = taskDisplay(displays, windows: windows),
            let display = content.displays.first(where: { $0.displayID == shown.id })
        else { throw HelperError("Groot couldn't find a display.") }
        let hidden = content.applications.filter(Self.hidden)
        let filter = SCContentFilter(display: display, excludingApplications: hidden, exceptingWindows: [])
        let scale = Double(filter.pointPixelScale)
        let pixels = (width: Double(display.width) * scale, height: Double(display.height) * scale)
        let shrink = min(1, ScreenGrab.longestEdge / max(pixels.width, pixels.height, 1))
        let config = SCStreamConfiguration()
        config.width = Int(pixels.width * shrink)
        config.height = Int(pixels.height * shrink)
        config.showsCursor = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        try checkActive()
        let seen = Geometry(
            windows: windows,
            width: image.width, height: image.height,
            pointsPerPixel: Double(display.width) / Double(image.width),
            display: shown.id, bounds: shown.bounds, origin: shown.bounds.origin)
        let screen = try Self.encoded(image, seen, display: shown, of: displays.count)
        geometry = seen
        return screen
    }

    /// The task's window where it is, behind the app the user went to.
    private func lookBehind(_ note: String) async throws -> JSON {
        guard let app = targetApp, let seen = WindowBehind.main(of: app) else {
            geometry = nil
            return ["ok": true, "note": "\(note) The user is working in another app, and the task's shows no window."]
        }
        let about = "\(note) The user is working in another app, so \(seen.name) stays behind it: click its controls by "
            + "`element`. Typing, keys and scrolling wait until the user pauses, so send those in one do_steps call."
        guard Permissions.screenRecording, !(seen.stopsDrawing && seen.isHidden) else {
            geometry = nil
            let outline: WindowOutline
            if let cached = lastOutline, cached.0 == seen.window.id { outline = cached.1 } else { outline = await seen.read() }
            try checkActive()
            return ["ok": true, "note": "\(about) Its window now, as text:\n\(outline.start())"]
        }
        return ["ok": true, "note": about, "screen": try await picture(of: seen)]
    }

    /// One window as a JPEG, without whatever covers it.
    private func picture(of seen: WindowBehind) async throws -> JSON {
        let clock = ContinuousClock()
        let started = clock.now
        defer { captureTime += clock.now - started }
        let displays = Display.all(), frame = seen.window.frame
        guard let shown = Display.most(of: frame, in: displays) ?? displays.first else {
            throw HelperError("Groot couldn't find a display.")
        }
        let filter = try await seen.filter()
        let scale = Double(filter.pointPixelScale)
        let shrink = min(1, ScreenGrab.longestEdge / max(frame.width * scale, frame.height * scale, 1))
        let config = SCStreamConfiguration()
        config.width = max(1, Int(frame.width * scale * shrink))
        config.height = max(1, Int(frame.height * scale * shrink))
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        try checkActive()
        let view = Geometry(
            windows: [seen.window], width: image.width, height: image.height,
            pointsPerPixel: frame.width / Double(image.width), display: shown.id, bounds: shown.bounds,
            origin: frame.origin, alone: seen.window)
        var screen = try Self.encoded(image, view, display: shown, of: displays.count)
        screen["app"] = "the user's own. This is \(seen.name)'s window, behind it"
        geometry = view
        return screen
    }

    /// A part of the latest screenshot, at the display's own resolution: for
    /// small text, icons and precise points. Coordinates after it are pixels
    /// of the zoomed picture, until the next screenshot.
    private func zoom(_ command: JSON) async throws -> JSON {
        guard Permissions.screenRecording else {
            throw HelperError("Groot needs Screen Recording to see the screen: grant it from Groot's menu.")
        }
        guard let latest = geometry else {
            throw HelperError("Take a screenshot first: a zoom is a part of the latest one.")
        }
        let clock = ContinuousClock()
        let started = clock.now
        defer { captureTime += clock.now - started }
        let (x, y) = try Self.pixel(command)
        let width = Int(try Self.number(command, "width")), height = Int(try Self.number(command, "height"))
        guard width >= 8, height >= 8 else { throw HelperError("A zoom needs at least 8x8 pixels.") }
        let corner = try latest.point(x: x, y: y)
        let right = min(latest.width, x + width), bottom = min(latest.height, y + height)
        let region = CGRect(
            x: corner.x, y: corner.y, width: Double(right - x) * latest.pointsPerPixel,
            height: Double(bottom - y) * latest.pointsPerPixel)
        let displays = Display.all()
        guard let shown = displays.first(where: { $0.id == latest.display }) else {
            throw HelperError("That display is gone. Take a new screenshot.")
        }
        let filter: SCContentFilter
        if let alone = latest.alone {
            guard let seen = targetApp.flatMap(WindowBehind.main), seen.window == alone else {
                throw HelperError("That window has closed or moved. Take a new screenshot.")
            }
            filter = try await seen.filter()
        } else {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let display = content.displays.first(where: { $0.displayID == latest.display }) else {
                throw HelperError("That display is gone. Take a new screenshot.")
            }
            filter = SCContentFilter(
                display: display, excludingApplications: content.applications.filter(Self.hidden), exceptingWindows: [])
        }
        let scale = Double(filter.pointPixelScale)
        let native = (width: region.width * scale, height: region.height * scale)
        let shrink = min(1, ScreenGrab.longestEdge / max(native.width, native.height, 1))
        let config = SCStreamConfiguration()
        // In points from the top-left corner of what is captured.
        let base = latest.alone?.frame ?? latest.bounds
        config.sourceRect = region.offsetBy(dx: -base.minX, dy: -base.minY)
        config.width = max(1, Int(native.width * shrink))
        config.height = max(1, Int(native.height * shrink))
        config.showsCursor = false
        let windows = latest.alone.map { [$0] } ?? ControlWindow.visible()
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        try checkActive()
        let zoomed = Geometry(
            windows: windows, width: image.width, height: image.height,
            pointsPerPixel: region.width / Double(image.width), display: latest.display, bounds: latest.bounds,
            origin: region.origin, alone: latest.alone)
        var screen = try Self.encoded(image, zoomed, display: shown, of: displays.count)
        screen["region"] = ["x": x, "y": y, "width": right - x, "height": bottom - y]
        screen["zoom"] = latest.pointsPerPixel / zoomed.pointsPerPixel
        geometry = zoomed
        return screen
    }

    /// The JPEG and what the model needs to read it, including where the
    /// user's own pointer is (the picture never shows it).
    private static func encoded(_ image: CGImage, _ geometry: Geometry, display: Display, of count: Int) throws -> JSON {
        guard
            let jpeg = NSBitmapImageRep(cgImage: image).representation(
                using: .jpeg, properties: [.compressionFactor: 0.7])
        else { throw HelperError("Groot couldn't encode the screenshot.") }
        let pointer = PointerSpot.locate(
            CGEvent(source: nil)?.location ?? .zero, origin: geometry.origin,
            pointsPerPixel: geometry.pointsPerPixel, width: image.width, height: image.height)
        return [
            "image_base64": jpeg.base64EncodedString(), "width": image.width, "height": image.height,
            "app": NSWorkspace.shared.frontmostApplication?.localizedName ?? "",
            "display": display.number, "displays": count, "display_name": display.name,
            "pointer": ["x": pointer.x, "y": pointer.y, "inside": pointer.inside],
        ]
    }

    /// The display a task step is about: the one the model asked to see, else
    /// the one holding most of the task app's front window, else the one with
    /// the user's pointer.
    private func taskDisplay(_ displays: [Display], windows: [ControlWindow]) -> Display? {
        if let chosen = displays.first(where: { $0.id == chosenDisplay }) { return chosen }
        if let app = targetApp,
            let window = windows.first(where: { $0.pid == app.processIdentifier && $0.layer == 0 }),
            let display = Display.most(of: window.frame, in: displays)
        {
            return display
        }
        let pointer = CGEvent(source: nil)?.location ?? .zero
        return displays.first { $0.bounds.contains(pointer) } ?? displays.first
    }

    /// Screenshots show display `number` until a step picks an app.
    private func choose(display number: Int) throws {
        let displays = Display.all()
        guard let display = displays.first(where: { $0.number == number }) else {
            throw HelperError("There is no display \(number): this Mac has \(displays.count).")
        }
        chosenDisplay = display.id
    }

    /// Never in a screenshot: Groot's own windows and off-limits apps.
    private static func hidden(_ app: SCRunningApplication) -> Bool {
        app.processID == getpid() || ControlRules.offLimits.contains(app.bundleIdentifier)
    }

    /// Starts watching the task's display (or every display, for a step that
    /// may put a window on any of them) just before a step acts. Nil without
    /// Screen Recording: the step then waits a fixed time.
    private func watching(everyDisplay: Bool = false) async throws -> ScreenWatch? {
        try checkActive()
        guard Permissions.screenRecording else { return nil }
        let displays = Display.all()
        let watched =
            everyDisplay
            ? displays.map(\.id) : taskDisplay(displays, windows: ControlWindow.visible()).map { [$0.id] } ?? []
        let watch = try await ScreenWatch.start(watched, hidden: Self.hidden)
        try checkActive()
        return watch
    }

    /// `note` once the screen has answered the step, saying so when nothing
    /// changed, so the model doesn't take a step that did nothing as done.
    private func settled(_ watch: ScreenWatch?, _ note: String, _ patience: Patience = .input) async throws
        -> String
    {
        let clock = ContinuousClock()
        let started = clock.now
        defer { settleTime += clock.now - started }
        guard let watch else {
            try await Task.sleep(for: patience == .input ? .milliseconds(600) : .seconds(2))
            return note
        }
        let changed = try await watch.settle(
            on: { [self] in taskDisplay(Display.all(), windows: ControlWindow.visible())?.id },
            patience: endsTask ? patience.untilChange : patience,
            check: { [self] in try checkActive() })
        return changed ? note : "\(note) The screen didn't change."
    }

    // MARK: Asking the user

    /// Says and shows what Groot is about to do, and waits for Do it or Stop,
    /// clicked or said (Confirm.swift).
    private func ask(_ what: String, for commit: Commit?, review seconds: Double? = nil) async -> CardAnswer {
        let confirmation = Confirmation(what, commit: commit, panel: panel, review: seconds)
        self.confirmation = confirmation
        let timeout = Task { [weak confirmation] in
            guard let deadline = Self.stepDeadline else { return }
            do { try await Task.sleep(until: deadline, clock: .continuous) } catch { return }
            confirmation?.resolve(.no)
        }
        defer { timeout.cancel() }
        let answer = await confirmation.ask(voice: voice)
        self.confirmation = nil
        // The card must be gone before the step it allowed, so nothing lands
        // on it: wait for that rather than a fixed time (it usually already is).
        for _ in 0..<10 where panel.isVisible {
            try? await Task.sleep(for: .milliseconds(30))
        }
        return answer
    }

    /// Goes ahead, or asks the user first unless they have just said yes to this
    /// in that window (Consent.swift). True when it asked: the screen may have
    /// changed while the card was up, so the target is looked at again.
    @discardableResult
    private func check(
        _ decision: ControlDecision, in app: NSRunningApplication, _ window: ControlWindow? = nil
    ) async throws -> Bool {
        try checkActive()
        switch decision {
        case .allow: return false
        case .refuse(let reason): throw HelperError(reason)
        case .confirm(let what, let commit):
            let place = place(in: app, window)
            let covered = consent.covers(commit, in: place)
            if !covered {
                let answer = await ask(what, for: commit)
                consent.answered(answer, to: commit, in: place)
                switch answer {
                case .yes: try checkActive()
                case .no: throw HelperError("The user said no to: \(what). Stop and tell them.")
                case .said(let words): throw CardReply(said: words)
                }
            }
            consent.used(for: commit, in: place)
            return !covered
        }
    }

    // MARK: Plumbing

    /// An app Groot may work in: not Groot itself and not off limits.
    private static func controllable(_ app: NSRunningApplication?) -> NSRunningApplication? {
        guard let app, !app.isTerminated, app.processIdentifier != getpid(),
            ControlRules.app(app.bundleIdentifier ?? "") == .allow
        else { return nil }
        return app
    }

    /// The app the user is in. When Groot's own panel is in front, the one
    /// whose window is on top.
    private static func appInUse() -> NSRunningApplication? {
        let front = NSWorkspace.shared.frontmostApplication
        guard front?.processIdentifier == getpid() else { return controllable(front) }
        return controllable(
            ControlWindow.visible().first { $0.layer == 0 }.flatMap {
                NSRunningApplication(processIdentifier: $0.pid)
            })
    }

    /// Waits for the task's app to say what has the keyboard: Slack, Chrome and
    /// the like don't until asked for their page's tree.
    private func awaitFocus() async {
        guard let app = targetApp, !app.isTerminated else { return }
        let element = AXUIElementCreateApplication(app.processIdentifier)
        let unknown = { AX.element(element, kAXFocusedUIElementAttribute) == nil }
        guard unknown() else { return }
        let end = Elements.expose(app.processIdentifier)
        while unknown(), ContinuousClock.now < end { try? await Task.sleep(for: .milliseconds(50)) }
    }

    /// Brings the task's app to the front, switching to its desktop if it is on
    /// another one, unless it is there already. macOS doesn't let an app in the
    /// background activate another, so this goes through Accessibility.
    private func bringForward() async throws {
        guard let app = targetApp, Permissions.accessibility else { return }
        let name = app.localizedName ?? "The app"
        guard !app.isTerminated else {
            targetApp = nil
            throw HelperError("\(name) has quit.")
        }
        let pid = app.processIdentifier
        let inFront = { NSWorkspace.shared.frontmostApplication?.processIdentifier == pid }
        if inFront() { return }
        try await takeTurn()
        try checkActive()
        if inFront() { return }
        // macOS may leave an app with no window behind the one in front.
        let failure = {
            HelperError(Self.isWindowless(pid) ? Self.windowless(name) : "Groot couldn't bring \(name) to the front.")
        }
        let element = AXUIElementCreateApplication(pid)
        guard AXUIElementSetAttributeValue(element, kAXFrontmostAttribute as CFString, kCFBooleanTrue) == .success
        else { throw failure() }
        var waited = 0
        while !inFront() {
            guard waited < 40 else { throw failure() }
            try await Task.sleep(for: .milliseconds(50))
            waited += 1
        }
        tookFront = true
        // Switching desktops animates: wait for the app's windows to appear.
        waited = 0
        while waited < 20, !ControlWindow.visible().contains(where: { $0.pid == pid }) {
            try await Task.sleep(for: .milliseconds(50))
            waited += 1
        }
        if waited > 0 {
            // They appeared only after a desktop switch, whose slide has no
            // signal to wait on and swallows clicks: let it finish.
            try await Task.sleep(for: .milliseconds(250))
            return
        }
        // Same desktop: ready as soon as the front window holds still.
        var last: CGRect?
        for _ in 0..<13 {
            let frame = ControlWindow.visible().first(where: { $0.pid == pid && $0.layer == 0 })?.frame
            if let frame, frame == last { return }
            last = frame
            try await Task.sleep(for: .milliseconds(30))
        }
    }

    /// Before a step takes the front: when the user is working in another app,
    /// waits until they come back or pause, and remembers to give it back. The
    /// app a task opens first is what they are waiting for: that comes at once.
    private func takeTurn(toOpen: Bool = false) async throws {
        try checkActive()
        if toOpen, !tookFront { return }
        let end = ContinuousClock.now + Self.turnWithin
        while userPlace.isAway(from: targetApp) {
            try checkActive()
            if UserPlace.handsAreStill(), !isAsking {
                lent = NSWorkspace.shared.frontmostApplication
                return
            }
            guard ContinuousClock.now < end else {
                throw HelperError(
                    "Not done: this step needs the front, and the user is busy in another app. Do what can be done by "
                        + "clicking controls by `element`; otherwise stop and say what is left.")
            }
            try await Task.sleep(for: .milliseconds(100))
        }
    }

    /// Puts back the app a step took the front from, unless the user has moved on.
    private func giveBackFront() {
        guard let user = lent else { return }
        lent = nil
        if !userPlace.isAway(from: targetApp) { userPlace.giveBack(to: user) }
    }

    /// Puts `window` above its app's other windows, so it takes the click
    /// instead of handing it to the window that was in front of it.
    private func raise(_ window: ControlWindow) async throws {
        guard window.layer == 0,
            ControlWindow.visible().first(where: { $0.pid == window.pid && $0.layer == 0 }) != window
        else { return }
        let windows = AX.value(AXUIElementCreateApplication(window.pid), kAXWindowsAttribute) as? [AXUIElement] ?? []
        guard let match = windows.first(where: { AX.frame($0) == window.frame }) else { return }
        AXUIElementPerformAction(match, kAXRaiseAction as CFString)
        for _ in 0..<10 {
            if ControlWindow.visible().first(where: { $0.pid == window.pid && $0.layer == 0 })?.id == window.id {
                return
            }
            try await Task.sleep(for: .milliseconds(30))
        }
    }

    /// The task's app, in front. Text goes only into a field Groot can see
    /// is not a password field; a key, also when nothing is focused.
    private func keyboardTarget(typing: Bool) throws -> NSRunningApplication {
        guard let app = targetApp, !app.isTerminated,
            NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier
        else { throw HelperError("Groot can't tell which app would get the keys. Click into it first.") }
        let focus = AX.element(AXUIElementCreateApplication(app.processIdentifier), kAXFocusedUIElementAttribute)
        if typing, focus == nil {
            throw HelperError("Nothing is focused in \(app.localizedName ?? "that app"). Click the field first.")
        }
        let decision = ControlRules.type(
            role: focus.flatMap { AX.string($0, kAXRoleAttribute) } ?? "",
            subrole: focus.flatMap { AX.string($0, kAXSubroleAttribute) }, bundleID: app.bundleIdentifier ?? "")
        if case .refuse(let reason) = decision { throw HelperError(reason) }
        return app
    }

    /// What the latest screenshot showed at `pixel`, and where it is now. Its
    /// app becomes the task's app and comes to the front, with that window on top.
    private func target(at pixel: (x: Int, y: Int)) async throws -> Target {
        guard let geometry else {
            throw HelperError("Take a screenshot first: coordinates are pixels in the latest screenshot.")
        }
        let seen = try geometry.point(x: pixel.x, y: pixel.y)
        guard let window = geometry.windows.first(where: { $0.frame.contains(seen) }) else {
            throw HelperError(
                "There is no app window at that point."
                    + (MenuBar.isInBar(seen, displays: Display.all().map(\.bounds))
                        ? " For the menu bar, shown or hidden, click a menu or a status icon by its name alone, "
                            + "without a position: list_windows names the status icons." : ""))
        }
        guard let app = NSRunningApplication(processIdentifier: window.pid), let bundleID = app.bundleIdentifier
        else { throw HelperError("Groot couldn't tell which app is at that point.") }
        if window.layer > 0, window.pid == ControlWindow.statusApp {
            // Its app stays in the background: coming forward would close it.
            if case .refuse(let reason) = ControlRules.statusPanel(bundleID) { throw HelperError(reason) }
        } else {
            if case .refuse(let reason) = ControlRules.app(bundleID) { throw HelperError(reason) }
            targetApp = app
            try await bringForward()
            try await raise(window)
        }
        guard let spot = ControlWindow.locate(seen, captured: geometry.windows, current: ControlWindow.visible())
        else { throw HelperError("That window has closed, changed size or is covered. Take a new screenshot.") }
        return try Target(at: spot.point, window: spot.window, app: app)
    }

    /// The task's app, brought to the front, and its front window: where a step
    /// that gives no position goes. `act` says what for ("scroll", "type in").
    private func frontWindow(to act: String) async throws -> (app: NSRunningApplication, window: ControlWindow) {
        guard let app = targetApp, !app.isTerminated else {
            throw HelperError("There is no app to \(act). Click into it, then ask again.")
        }
        try await bringForward()
        guard let window = ControlWindow.visible().first(where: { $0.pid == app.processIdentifier && $0.layer == 0 })
        else { throw HelperError("\(app.localizedName ?? "That app") has no window to \(act).") }
        return (app, window)
    }

    /// The spot at `pixel` or, given a name, the control so named nearest it
    /// in the same window (ControlElements.swift). A name without a pixel is
    /// the only control so named in the task app's front window.
    private func aim(at pixel: (x: Int, y: Int)?, named name: String?) async throws -> Target {
        guard let pixel else {
            guard let name else { throw HelperError("A click needs a position or a name.") }
            // What a status icon opened is over everything else.
            if let pid = ControlWindow.statusApp, let app = NSRunningApplication(processIdentifier: pid),
                ControlRules.statusPanel(app.bundleIdentifier ?? "") == .allow,
                let panel = MenuBar.openMenu(of: pid), let item = try? await Elements.only(name, in: panel)
            {
                return try Target(at: item.center, window: panel, app: app)
            }
            // An open menu is what the app is waiting on.
            if let app = targetApp, let menu = MenuBar.openMenu(of: app.processIdentifier),
                let item = try? await Elements.only(name, in: menu)
            {
                return try Target(at: item.center, window: menu, app: app)
            }
            let (app, window) = try await frontWindow(to: "click in")
            return try Target(at: try await Elements.only(name, in: window).center, window: window, app: app)
        }
        let spot = try await target(at: pixel)
        guard let name else { return spot }
        // No control by that name (a tab whose title changed, a page too big
        // to search): the model's pixel, checked like any click, saves a round.
        guard let found = try? await Elements.named(name, roles: Elements.clickable, in: spot.window, near: spot.point)
        else { return spot }
        return try Target(at: found.center, window: spot.window, app: spot.app)
    }

    private func verified(_ original: Target, at pixel: (x: Int, y: Int)?, named name: String? = nil)
        async throws -> Target
    {
        try checkActive()
        let latest = try await aim(at: pixel, named: name)
        // By name, the same control must still be where it was: not another one
        // with that name that moved closer.
        guard original.window.id == latest.window.id, original.label == latest.label,
            name == nil || hypot(original.point.x - latest.point.x, original.point.y - latest.point.y) < 2
        else {
            throw HelperError("The target changed before Groot could act.")
        }
        // Finding it took a moment too.
        try checkActive()
        return latest
    }

    private static func pixel(_ command: JSON) throws -> (x: Int, y: Int) {
        (Int(try number(command, "x")), Int(try number(command, "y")))
    }

    private static func string(_ command: JSON, _ key: String) throws -> String {
        guard let value = command[key] as? String, !value.isEmpty else { throw HelperError("“\(key)” is missing.") }
        return value
    }

    private static func optionalString(_ command: JSON, _ key: String) -> String? {
        guard let value = command[key] as? String, !value.trimmingCharacters(in: .whitespaces).isEmpty else {
            return nil
        }
        return value
    }

    private static func number(_ command: JSON, _ key: String) throws -> Double {
        guard let value = command[key] as? NSNumber else { throw HelperError("“\(key)” is missing.") }
        return value.doubleValue
    }
}

/// Screenshot pixels to screen points, for the display the screenshot showed.
struct Geometry {
    let windows: [ControlWindow]
    let width: Int
    let height: Int
    let pointsPerPixel: Double
    /// The display the screenshot showed, and where it was then.
    let display: CGDirectDisplayID
    let bounds: CGRect
    /// Where the picture's top-left pixel is: the display's corner, a window's or a zoom's.
    let origin: CGPoint
    /// The window it shows alone, wherever that is and whatever covers it.
    var alone: ControlWindow?
    /// A point for the marker alone, or nil to use the usual guarded window target.
    func markerPoint(at pixel: (x: Int, y: Int), dragging: Bool) throws -> CGPoint? {
        let seen = try point(x: pixel.x, y: pixel.y)
        if windows.contains(where: { $0.frame.contains(seen) }) {
            return nil
        }
        guard !dragging else {
            throw HelperError("Move within the window where the button is held, or release it first.")
        }
        return seen
    }

    func point(x: Int, y: Int) throws -> CGPoint {
        guard (0..<width).contains(x), (0..<height).contains(y) else {
            throw HelperError("(\(x), \(y)) is outside the screenshot, which is \(width)x\(height) pixels.")
        }
        guard CGDisplayIsActive(display) != 0, CGDisplayBounds(display) == bounds else {
            throw HelperError("The display changed since that screenshot. Take a new one.")
        }
        return CGPoint(x: origin.x + Double(x) * pointsPerPixel, y: origin.y + Double(y) * pointsPerPixel)
    }

    /// The pixel a screen point falls on (outside the picture, past its edge).
    func pixel(of point: CGPoint) -> (x: Int, y: Int) {
        (Int(((point.x - origin.x) / pointsPerPixel).rounded(.down)),
         Int(((point.y - origin.y) / pointsPerPixel).rounded(.down)))
    }
}

/// Part of `Groot --self-test`: mapping pixels of a screenshot and of a zoom.
enum GeometryTests {
    @MainActor static func run() -> Bool {
        // Arrange
        let display = CGMainDisplayID()
        let bounds = CGDisplayBounds(display)
        let full = Geometry(
            windows: [], width: 1000, height: 600, pointsPerPixel: 2, display: display, bounds: bounds,
            origin: bounds.origin)
        let crop = CGPoint(x: bounds.minX + 200, y: bounds.minY + 100)
        let window = ControlWindow(
            pid: 42, id: 71, layer: 0, frame: CGRect(origin: crop, size: CGSize(width: 200, height: 200)))
        let zoomed = Geometry(
            windows: [window], width: 400, height: 400, pointsPerPixel: 0.5, display: display, bounds: bounds,
            origin: crop)

        // Act
        let corner = try? full.point(x: 100, y: 50)
        let inZoom = try? zoomed.point(x: 40, y: 20)
        let outside = (try? zoomed.point(x: 400, y: 0)) == nil
        let desktop = try? full.markerPoint(at: (100, 50), dragging: false)
        let needsWindow = try? zoomed.markerPoint(at: (40, 20), dragging: false) == nil
        let drag = try? full.markerPoint(at: (100, 50), dragging: true)
        let pastEdge = try? full.markerPoint(at: (1000, 50), dragging: false)
        let back = zoomed.pixel(of: CGPoint(x: bounds.minX + 220, y: bounds.minY + 110))
        let ending = Patience.opening.untilChange
        let control = Controller(panel: Panel(model: PanelModel(seedling: SeedlingModel())))
        ControlWindow.statusApp = 42
        control.end()

        // Assert
        let checks = [
            ("screenshot pixel to point", corner == CGPoint(x: bounds.minX + 200, y: bounds.minY + 100)),
            ("zoom pixel to point", inZoom == CGPoint(x: bounds.minX + 220, y: bounds.minY + 110)),
            ("zoom refuses pixels past its edge", outside),
            ("the pointer reaches bare desktop", desktop == corner && desktop != nil),
            ("an app hover still needs a window target", needsWindow == true),
            ("a held button cannot move onto the desktop", drag == nil),
            ("the marker stays inside the screenshot", pastEdge == nil),
            ("point back to zoom pixel", back.x == 40 && back.y == 20),
            ("the app of a status icon is forgotten with the question", ControlWindow.statusApp == nil),
            (
                "the last step gets as long to do something, and no longer after it has",
                ending.react == Patience.opening.react && ending.limit == Patience.opening.limit
                    && ending.quiet == .zero && ending.afterChange == .zero
            ),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") geometry: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}

/// What is under a point now: the window there and its app, and the label of
/// the button (or link, or menu item) a click would press.
private struct Target {
    let window: ControlWindow
    /// Where on the screen that spot is now.
    let point: CGPoint
    let app: NSRunningApplication
    let label: String?
    /// The item, when the point is on an open menu or pop-up's item.
    let menuItem: AXUIElement?
    /// Whether the point is in a text field: clicking there only puts the cursor in it.
    let isField: Bool

    var spot: Spot {
        Spot(label: label, app: app.localizedName ?? "that app", bundleID: app.bundleIdentifier ?? "")
    }

    private static let pressable: Set<String> = [
        "AXButton", "AXLink", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton",
    ]

    init(at point: CGPoint, window: ControlWindow, app: NSRunningApplication) throws {
        self.window = window
        self.point = point
        self.app = app
        // Asked of the app itself, so Groot's own click-through windows never answer.
        var found: AXUIElement?
        guard
            AXUIElementCopyElementAtPosition(
                AXUIElementCreateApplication(window.pid), Float(point.x), Float(point.y), &found) == .success,
            var element = found
        else {
            label = nil
            menuItem = nil
            isField = false
            return
        }
        if AX.string(element, kAXRoleAttribute) == "AXSecureTextField"
            || AX.string(element, kAXSubroleAttribute) == kAXSecureTextFieldSubrole
        {
            throw HelperError("Groot doesn't control password fields.")
        }
        let field = Elements.fields.contains(AX.string(element, kAXRoleAttribute) ?? "")
        let own = Self.text(of: element)
        for _ in 0..<4 {
            let role = AX.string(element, kAXRoleAttribute) ?? ""
            if Self.pressable.contains(role) {
                label = Self.text(of: element) ?? own
                menuItem = role == "AXMenuItem" && window.layer > 0 ? element : nil
                isField = false
                return
            }
            guard let parent = AX.element(element, kAXParentAttribute) else { break }
            element = parent
        }
        label = own
        menuItem = nil
        isField = field
    }

    private static func text(of element: AXUIElement) -> String? {
        [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute]
            .lazy.compactMap { AX.string(element, $0) }
            .first { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }
}

/// The loopback endpoint Groot's computer server sends steps to.
final class ControlServer {
    private static let maxRequest = 64 * 1024
    private let listener: NWListener
    private let token = (0..<32).map { _ in String(format: "%02x", UInt8.random(in: .min ... .max)) }.joined()
    private let linkPath: URL
    private let queue = DispatchQueue(label: "local.groot.control")
    private let handle: @MainActor (JSON) async -> JSON

    init?(linkPath: URL, handle: @escaping @MainActor (JSON) async -> JSON) {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        guard let listener = try? NWListener(using: parameters) else { return nil }
        self.listener = listener
        self.linkPath = linkPath
        self.handle = handle
        listener.stateUpdateHandler = { [weak self] state in
            if case .ready = state { self?.publish() }
        }
        listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
        listener.start(queue: queue)
    }

    func stop() {
        listener.cancel()
        try? FileManager.default.removeItem(at: linkPath)
    }

    /// The port and token, readable only by the user, for the computer server.
    private func publish() {
        guard let port = listener.port?.rawValue,
            let data = try? JSONSerialization.data(withJSONObject: ["port": Int(port), "token": token])
        else { return }
        try? FileManager.default.removeItem(at: linkPath)
        FileManager.default.createFile(atPath: linkPath.path, contents: data, attributes: [.posixPermissions: 0o600])
    }

    private func accept(_ connection: NWConnection) {
        connection.start(queue: queue)
        receive(connection, buffer: Data())
    }

    private func receive(_ connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: Self.maxRequest) {
            [weak self] data, _, done, error in
            guard let self else { return }
            var buffer = buffer
            if let data { buffer.append(data) }
            if buffer.count > Self.maxRequest { return self.refuse(connection, 413, "Too large.") }
            guard let request = HTTPRequest(buffer) else {
                if done || error != nil { connection.cancel() } else { self.receive(connection, buffer: buffer) }
                return
            }
            self.serve(request, on: connection)
        }
    }

    private func serve(_ request: HTTPRequest, on connection: NWConnection) {
        guard request.method == "POST", request.path == "/control" else {
            return refuse(connection, 404, "Not found.")
        }
        guard request.headers["authorization"] == "Bearer \(token)" else {
            return refuse(connection, 401, "Wrong token.")
        }
        guard let command = (try? JSONSerialization.jsonObject(with: request.body)) as? JSON else {
            return refuse(connection, 400, "Not a JSON object.")
        }
        Task { @MainActor in
            let reply = await self.handle(command)
            self.respond(connection, 200, reply)
        }
    }

    private func refuse(_ connection: NWConnection, _ status: Int, _ reason: String) {
        respond(connection, status, ["ok": false, "error": reason])
    }

    private func respond(_ connection: NWConnection, _ status: Int, _ body: JSON) {
        let data = (try? JSONSerialization.data(withJSONObject: body)) ?? Data("{}".utf8)
        let head =
            "HTTP/1.1 \(status) \(status == 200 ? "OK" : "Error")\r\nContent-Type: application/json\r\n"
            + "Content-Length: \(data.count)\r\nConnection: close\r\n\r\n"
        connection.send(content: Data(head.utf8) + data, completion: .contentProcessed { _ in connection.cancel() })
    }
}

/// One HTTP/1.1 request with a Content-Length body; nil until it has all arrived.
private struct HTTPRequest {
    let method: String
    let path: String
    let headers: [String: String]
    let body: Data

    init?(_ buffer: Data) {
        guard let end = buffer.range(of: Data("\r\n\r\n".utf8)) else { return nil }
        let lines = String(decoding: buffer[..<end.lowerBound], as: UTF8.self).components(separatedBy: "\r\n")
        let start = lines.first?.split(separator: " ") ?? []
        guard start.count >= 2 else { return nil }
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":") else { continue }
            headers[line[..<colon].lowercased()] = line[line.index(after: colon)...]
                .trimmingCharacters(in: .whitespaces)
        }
        // A negative length would trap below, before the token is checked.
        let length = max(0, Int(headers["content-length"] ?? "0") ?? 0)
        let body = buffer[end.upperBound...]
        guard body.count >= length else { return nil }
        method = String(start[0])
        path = String(start[1])
        self.headers = headers
        self.body = Data(body.prefix(length))
    }
}
