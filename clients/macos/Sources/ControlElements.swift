// Finding a button, link or field by its name, through Accessibility.
//
// The model clicks in screenshot pixels, and a guess a few pixels off misses a
// small button. When it also names what it means ("Reply", the "To" field), the
// helper looks for that control in the window it aimed at and acts on its exact
// middle. The name only picks the control: the click still goes through the
// same checks (ControlRules) as any other, and password fields are never chosen.
//
// A name without a position ("click Reply", which nobody looked at the screen
// for) must mean exactly one control: `only` finds it or does nothing.

import AppKit
import ApplicationServices

@MainActor
enum Elements {
    /// Controls a click can mean.
    static let clickable = Set([
        "AXButton", "AXLink", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton",
        "AXTab", "AXDisclosureTriangle", "AXCell", "AXRow", "AXStaticText", "AXImage",
    ]).union(fields)
    /// Places to type into.
    nonisolated static let fields: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]
    /// Never read further into a window than this many elements.
    nonisolated private static let searchLimit = 4000
    /// Apps already asked to expose their web content (Chrome, Electron apps),
    /// and until when its tree may still be on its way.
    private static var opened: [pid_t: ContinuousClock.Instant] = [:]

    struct Found {
        let element: AXUIElement
        /// The control's middle, in screen points.
        let center: CGPoint
    }

    /// The control named `name` among `roles` in `window`, nearest `point`,
    /// that nothing covers. An exact name beats one that only contains it.
    static func named(_ name: String, roles: Set<String>, in window: ControlWindow, near point: CGPoint)
        async throws -> Found
    {
        let wanted = try wantedName(name)
        let app = AXUIElementCreateApplication(window.pid)
        let candidates = try await candidates(app, roles: roles, in: window, enough: .max) { label, isText in
            // A control beats a bit of text or a picture with the same name.
            match(label, wanted).map { $0 * 2 + (isText ? 1 : 0) }
        }
        let ranked = candidates.sorted {
            ($0.score, hypot($0.center.x - point.x, $0.center.y - point.y))
                < ($1.score, hypot($1.center.x - point.x, $1.center.y - point.y))
        }
        let visible = ControlWindow.visible()
        guard let found = ranked.first(where: { reachable($0, in: window, visible: visible, app: app) }) else {
            throw missing(name, covered: !ranked.isEmpty)
        }
        return Found(element: found.element, center: found.center)
    }

    /// The one control in `window` that `name` can mean, for a click nobody
    /// chose a position for: none when several could be meant.
    static func only(_ name: String, in window: ControlWindow) async throws -> Found {
        let wanted = try wantedName(name)
        let app = AXUIElementCreateApplication(window.pid)
        let candidates = try await candidates(app, roles: clickable, in: window, enough: SpokenName.exact) {
            SpokenName.rank($0, wanted, isText: $1)
        }
        let visible = ControlWindow.visible()
        let reached = candidates.filter { reachable($0, in: window, visible: visible, app: app) }
        guard let best = reached.map(\.score).min() else { throw missing(name, covered: !candidates.isEmpty) }
        let closest = reached.filter { $0.score == best }
        guard let index = SpokenName.single(closest.map(\.frame)) else {
            throw HelperError(
                "Several controls are named “\(name)” in that window. Give the position of the one you mean.")
        }
        return Found(element: closest[index].element, center: closest[index].center)
    }

    private static func wantedName(_ name: String) throws -> String {
        let wanted = normal(name)
        guard !wanted.isEmpty else { throw HelperError("The name is empty.") }
        return wanted
    }

    private static func missing(_ name: String, covered: Bool) -> HelperError {
        HelperError(
            covered
                ? "The control named “\(name)” is covered or off screen. Take a new screenshot."
                : "There is no control named “\(name)” in that window. Click by its position alone.")
    }

    /// Whether a click at the candidate's middle would reach it: nothing covers it.
    private static func reachable(
        _ candidate: Candidate, in window: ControlWindow, visible: [ControlWindow], app: AXUIElement
    ) -> Bool {
        visible.first(where: { $0.frame.contains(candidate.center) }) == window
            && hits(candidate.element, at: candidate.center, in: app)
    }

    /// Every control in `window` that `rank` gives a score, lower being better.
    /// Without one scoring `enough` or better, an app that shows its web
    /// content only when asked is asked for it first.
    private static func candidates(
        _ app: AXUIElement, roles: Set<String>, in window: ControlWindow, enough: Int,
        rank: (_ label: String, _ isText: Bool) -> Int?
    ) async throws -> [Candidate] {
        var candidates = search(app, roles: roles, in: window, rank: rank)
        let lacking = { !candidates.contains { $0.score <= enough } }
        if lacking() {
            // The tree is built in the background: look again until it shows up.
            let end = expose(window.pid)
            while lacking(), ContinuousClock.now < end {
                try await Task.sleep(for: .milliseconds(50))
                candidates = search(app, roles: roles, in: window, rank: rank)
            }
        }
        return candidates
    }

    /// Asks an app that builds its web content's tree only when asked (Chrome,
    /// Electron apps such as Slack) to do so, once. Until then it doesn't even
    /// say what has the keyboard. Returns when the tree should be there.
    @discardableResult
    static func expose(_ pid: pid_t) -> ContinuousClock.Instant {
        if let end = opened[pid] { return end }
        let chromium = isChromium(pid)
        let answer = PageAccess.open(pid, by: chromium ? .enhanced : .manual, for: .front)
        // Chrome starts on its tree two seconds after it is asked. An app that
        // says no usually has none, but some build it all the same.
        let wait = answer == .switchedOn ? (chromium ? 3500 : 1500) : 400
        let end = ContinuousClock.now + .milliseconds(wait)
        // One too busy to answer, as when it is still starting, is asked again.
        if answer != .busy { opened[pid] = end }
        return end
    }

    /// Whether the app is Chrome or a browser made from it. They don't know
    /// Electron's setting, only the one VoiceOver uses, which every other Mac
    /// app has too and should not be given. All of them ship this loader, for
    /// web pages installed as apps.
    static func isChromium(_ pid: pid_t) -> Bool {
        NSRunningApplication(processIdentifier: pid)?.bundleURL.map(isChromium(at:)) ?? false
    }

    static func isChromium(at bundle: URL) -> Bool {
        let frameworks = bundle.appending(path: "Contents/Frameworks")
        let names = (try? FileManager.default.contentsOfDirectory(atPath: frameworks.path)) ?? []
        return names.contains {
            FileManager.default.fileExists(atPath: frameworks.appending(path: "\($0)/Helpers/app_mode_loader").path)
        }
    }

    /// Switches web content's tree back off in the apps Groot switched it on in.
    static func restore() {
        PageAccess.close(for: .front)
        opened.removeAll()
    }

    private struct Candidate {
        let element: AXUIElement
        let frame: CGRect
        /// Lower is better.
        let score: Int
        var label: String?

        /// The control's middle, in screen points.
        var center: CGPoint { CGPoint(x: frame.midX, y: frame.midY) }
    }

    private static let shape = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute,
    ]
    private static let texts: Set<String> = ["AXStaticText", "AXImage"]

    /// Every control in the window that `rank` gives a score, breadth first.
    private static func search(
        _ app: AXUIElement, roles: Set<String>, in window: ControlWindow,
        from roots: [AXUIElement]? = nil, limit: Int = searchLimit, labelsOnly: Bool = false,
        rank: (_ label: String, _ isText: Bool) -> Int?
    ) -> [Candidate] {
        var queue = roots ?? [windowElement(app, window)]
        var found: [Candidate] = []
        var seen = 0
        while seen < queue.count, seen < limit {
            let element = queue[seen]
            seen += 1
            let about = AX.values(element, shape)
            let role = about[0] as? String ?? ""
            // Never a password field, nor anything inside one.
            if role == "AXSecureTextField" || about[1] as? String == kAXSecureTextFieldSubrole { continue }
            if roles.contains(role), let frame = AX.rect(about[2], about[3]), frame.width > 0, frame.height > 0,
                window.frame.contains(CGPoint(x: frame.midX, y: frame.midY))
            {
                if labelsOnly {
                    let attributes = AX.values(element, [kAXTitleAttribute, kAXDescriptionAttribute])
                    if let text = attributes.compactMap({ $0 as? String }).first(where: {
                        !$0.isEmpty && $0.utf8.count <= 96 && !$0.contains(where: { $0.isNewline })
                    }) {
                        found.append(Candidate(element: element, frame: frame, score: 0, label: text))
                    }
                } else if let score = names(of: element, role: role)
                    .compactMap({ rank(normal($0), texts.contains(role)) }).min() {
                    found.append(Candidate(element: element, frame: frame, score: score))
                }
            }
            if queue.count < limit, let children = about[4] as? [AXUIElement] {
                queue += children.prefix(limit - queue.count)
            }
        }
        return found
    }

    /// The window's own element, or the app's when it can't be told apart.
    static func windowElement(_ app: AXUIElement, _ window: ControlWindow) -> AXUIElement {
        let windows = AX.value(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
        return windows.first(where: { AX.frame($0) == window.frame }) ?? app
    }

    /// Most labels a list holds, and how many controls are checked to fill it.
    private static let labelLimit = 40
    private static let labelTries = 160

    /// Only short labels of reachable controls in the task window, the page's
    /// own first (a browser's toolbar and tabs come after). No fields, values,
    /// static text or descendants of password controls. In Chrome and Electron
    /// apps, waits for the page's tree, which they build only once asked.
    static func labels(in window: ControlWindow) async throws -> [String] {
        let app = AXUIElementCreateApplication(window.pid)
        let roles: Set<String> = ["AXButton", "AXMenuButton", "AXLink", "AXTab", "AXCheckBox", "AXRadioButton"]
        let pages = { search(app, roles: ["AXWebArea"], in: window, limit: 1000) { _, _ in 0 }.map(\.element) }
        var webAreas = pages()
        if webAreas.isEmpty {
            let end = expose(window.pid)
            while webAreas.isEmpty, ContinuousClock.now < end {
                try await Task.sleep(for: .milliseconds(50))
                webAreas = pages()
            }
        }
        let inPage = webAreas.isEmpty
            ? [] : search(app, roles: roles, in: window, from: webAreas, labelsOnly: true) { _, _ in 0 }
        let rest = search(app, roles: roles, in: window, limit: 400, labelsOnly: true) { _, _ in 0 }
        let visible = ControlWindow.visible()
        var labels: [String] = []
        for candidate in (inPage + rest).prefix(labelTries)
        where reachable(candidate, in: window, visible: visible, app: app) {
            guard let label = candidate.label, !labels.contains(label) else { continue }
            labels.append(label)
            if labels.count == labelLimit { break }
        }
        return labels
    }

    private static func names(of element: AXUIElement, role: String) -> [String] {
        names(from: AX.values(element, naming), role: role)
    }

    /// The attributes a control's names come from, in the order `names(from:)` reads them.
    nonisolated static let naming = [
        kAXTitleAttribute, kAXDescriptionAttribute, kAXPlaceholderValueAttribute, kAXValueAttribute,
        kAXTitleUIElementAttribute,
    ]

    /// What people call a control: its title, description, placeholder or the
    /// label beside it. A field's contents are not its name; a static text's are.
    nonisolated static func names(from found: [CFTypeRef?], role: String) -> [String] {
        var names = found.prefix(fields.contains(role) ? 3 : 4).compactMap { $0 as? String }
        if let label = found.last ?? nil, CFGetTypeID(label) == AXUIElementGetTypeID() {
            // The type was checked on the line above.
            names += AX.values(label as! AXUIElement, [kAXValueAttribute, kAXTitleAttribute])
                .compactMap { $0 as? String }
        }
        return names
    }

    private static func match(_ name: String, _ wanted: String) -> Int? {
        if name == wanted { return 0 }
        return name.count <= wanted.count * 3 && name.contains(wanted) ? 1 : nil
    }

    /// Lower case, single spaces, without a trailing colon or ellipsis.
    nonisolated static func normal(_ text: String) -> String {
        text.lowercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
            .trimmingCharacters(in: CharacterSet(charactersIn: ":…. "))
    }

    /// Whether a click at `point` reaches `element` (or something inside it),
    /// so a control hidden behind another is never pressed by name.
    private static func hits(_ element: AXUIElement, at point: CGPoint, in app: AXUIElement) -> Bool {
        var found: AXUIElement?
        guard AXUIElementCopyElementAtPosition(app, Float(point.x), Float(point.y), &found) == .success,
            var current = found
        else { return false }
        for _ in 0..<8 {
            if CFEqual(current, element) { return true }
            guard let parent = AX.element(current, kAXParentAttribute) else { return false }
            current = parent
        }
        return false
    }
}

/// Apps whose web pages Accessibility can read because Groot switched it on.
/// The setting costs an app speed, so each is left as Groot found it once
/// neither the question in front nor the task in the background needs it, and
/// a browser once Groot quits (`BrowsersAhead`).
@MainActor
enum PageAccess {
    enum User { case front, background, ahead }

    /// How an app is asked: Electron's own setting, or the one Chrome and the
    /// browsers built on it answer to.
    enum Way: String {
        case manual = "AXManualAccessibility"
        case enhanced = "AXEnhancedUserInterface"
    }

    /// What an app said: `busy` when it was too busy to answer.
    enum Answer { case switchedOn, unchanged, busy }

    private struct Switch: Hashable {
        let pid: pid_t
        let way: Way
    }

    private static var switchedOn: [Switch: Set<User>] = [:]

    /// Asks the app for its web pages. `switchedOn` when this did it, so that
    /// they are only now being built.
    @discardableResult
    static func open(_ pid: pid_t, by way: Way, for user: User) -> Answer {
        let key = Switch(pid: pid, way: way)
        if switchedOn[key] != nil {
            switchedOn[key]?.insert(user)
            return .unchanged
        }
        let app = AXUIElementCreateApplication(pid)
        let isOn = { (AX.value(app, way.rawValue) as? Bool) == true }
        guard !isOn() else { return .unchanged }
        // Chrome says it doesn't know the setting, and switches it on all the same.
        let result = AXUIElementSetAttributeValue(app, way.rawValue as CFString, kCFBooleanTrue)
        guard result == .success || isOn() else { return result == .cannotComplete ? .busy : .unchanged }
        switchedOn[key] = [user]
        return .switchedOn
    }

    /// `user` is done: whatever nobody else needs is switched back off.
    static func close(for user: User) {
        for (key, users) in switchedOn where users.contains(user) {
            let left = users.subtracting([user])
            switchedOn[key] = left.isEmpty ? nil : left
            guard left.isEmpty, NSRunningApplication(processIdentifier: key.pid)?.isTerminated == false else { continue }
            AXUIElementSetAttributeValue(
                AXUIElementCreateApplication(key.pid), key.way.rawValue as CFString, kCFBooleanFalse)
        }
    }
}

/// A window's own close, minimize and full-screen buttons. macOS knows them for
/// every window, wherever the app draws them.
@MainActor
enum WindowButtons {
    private static let attributes = [
        kAXCloseButtonAttribute, kAXMinimizeButtonAttribute, kAXFullScreenButtonAttribute,
    ]
    /// How far outside a button a click still means it: they are tiny, and the
    /// model aims by eye.
    nonisolated private static let slack = 4.0

    /// The button of `window` a click at `point` is on, if any.
    static func button(at point: CGPoint, in window: ControlWindow) -> AXUIElement? {
        guard window.layer == 0 else { return nil }
        let element = Elements.windowElement(AXUIElementCreateApplication(window.pid), window)
        let buttons = attributes.compactMap { attribute in
            AX.element(element, attribute).flatMap { button in AX.frame(button).map { (button, $0) } }
        }
        return index(at: point, in: buttons.map(\.1)).map { buttons[$0].0 }
    }

    /// Which of `frames` a click at `point` means: the nearest it is on or just beside.
    nonisolated static func index(at point: CGPoint, in frames: [CGRect]) -> Int? {
        frames.indices
            .filter { frames[$0].insetBy(dx: -slack, dy: -slack).contains(point) }
            .min { distance(point, frames[$0]) < distance(point, frames[$1]) }
    }

    nonisolated private static func distance(_ point: CGPoint, _ frame: CGRect) -> Double {
        hypot(point.x - frame.midX, point.y - frame.midY)
    }
}

/// Which control a spoken name means, when nobody has looked at the screen.
enum SpokenName {
    /// The rank of a control whose whole label is the name.
    static let exact = 0

    /// How well a label answers to the name, lower being better, or nil. Both
    /// as `Elements.normal` leaves them. "play" is "Play (k)" but not "Playlists"
    /// or "Auto play"; two words or more may sit anywhere in a longer label.
    static func rank(_ label: String, _ wanted: String, isText: Bool) -> Int? {
        if label == wanted { return isText ? 1 : exact }
        guard !isText else { return nil }
        let word = NSRegularExpression.escapedPattern(for: wanted) + #"(?![\p{L}\p{N}])"#
        if label.range(of: "^" + word, options: .regularExpression) != nil { return 2 }
        if wanted.contains(" "), label.range(of: #"(?<![\p{L}\p{N}])"# + word, options: .regularExpression) != nil {
            return 3
        }
        return nil
    }

    /// The control these frames belong to, or nil when they are several. A
    /// button's own label or picture lies on it, so frames over one another
    /// count as one, and the smallest is the surest to click.
    static func single(_ frames: [CGRect]) -> Int? {
        guard let smallest = frames.indices.min(by: { area(frames[$0]) < area(frames[$1]) }) else { return nil }
        let middle = CGPoint(x: frames[smallest].midX, y: frames[smallest].midY)
        return frames.allSatisfy({ $0.contains(middle) }) ? smallest : nil
    }

    private static func area(_ frame: CGRect) -> CGFloat { frame.width * frame.height }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let button = CGRect(x: 100, y: 100, width: 80, height: 30)
        let icon = CGRect(x: 130, y: 105, width: 20, height: 20)
        let other = CGRect(x: 100, y: 400, width: 80, height: 30)
        let checks = [
            ("the whole label is best", rank("reply", "reply", isText: false) == 0),
            ("text that says it comes after", rank("reply", "reply", isText: true) == 1),
            ("a label may go on", rank("play (k)", "play", isText: false) == 2),
            ("not in the middle of a word", rank("playlists", "play", isText: false) == nil),
            ("one word only starts a label", rank("auto play", "play", isText: false) == nil),
            ("several words may be anywhere", rank("kanye west - gold digger", "gold digger", isText: false) == 3),
            ("longer text is not a label", rank("play the second one", "play", isText: true) == nil),
            ("signs in a name are only signs", rank("c++ (new)", "c++", isText: false) == 2),
            ("a button and its icon are one", single([button, icon]) == 1),
            ("two buttons are not", single([button, other]) == nil),
            ("nothing is not", single([]) == nil),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") name: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
