// A window as text, read through Accessibility: what a task in the background
// sees instead of a picture (ControlBackground.swift). One line per control or
// piece of text, in reading order. A control is named the same way here and
// when it is pressed, so the name the model read is the name it can use.
// Password fields, and anything inside them, are never read.

import AppKit
import ApplicationServices

/// One control, or one piece of text, in a window.
struct OutlineItem {
    enum Kind: Equatable {
        case text
        /// Pressed by its name: a button, a link, a tab, a checkbox.
        case control(String)
        /// Opens a menu of the system's, which would cover what the user is doing.
        case menu
        case field
        case progress
    }

    let kind: Kind
    /// What people call it, the one shown first.
    var names: [String]
    /// "on", "selected", "disabled".
    var states: [String] = []
    /// What a field holds, or how far along something is.
    var value: String?
    var frame = CGRect.zero
    /// On a web page, rather than part of the app around it.
    var inPage = false
    /// Nil only in the self-test.
    var element: AXUIElement?

    var name: String { names.first ?? "" }

    var isControl: Bool {
        if case .control = kind { return true }
        return false
    }

    /// "[checkbox, on] Weekly", "[field] To: “ariel@example.com”", or just the text.
    var line: String {
        let kind: String
        switch self.kind {
        case .text: return name
        case .control(let word): kind = word
        case .menu: kind = "menu"
        case .field: kind = "field"
        case .progress: kind = "progress"
        }
        let head = "[" + ([kind] + states).joined(separator: ", ") + "]"
        let held = value.map { self.kind == .field ? "“\($0)”" : $0 }
        let rest = name.isEmpty ? held ?? "" : name + (held.map { ": \($0)" } ?? "")
        return rest.isEmpty ? head : "\(head) \(rest)"
    }
}

/// What a window said when it was read.
struct WindowOutline {
    var items: [OutlineItem]
    /// It went on past what is read at once.
    var cut = false
    /// The web pages in it, frames within a page included.
    var pages: [AXUIElement] = []
    /// It has a web page with something on it.
    var hasPage: Bool { items.contains { $0.inPage } }
    var lines: [String] { items.map(\.line) }

    /// Its lines, or those of its web page alone.
    func lines(pageOnly: Bool) -> [String] { items.filter { $0.inPage || !pageOnly }.map(\.line) }

    /// Never read further into a window than this many elements, or this long.
    private static let mostElements = 4000
    private static let longestRead = Duration.seconds(5)
    /// How much of the window goes to the model at once.
    static let textLimit = 4000
    /// The longest a name, a line of text and a field's contents get.
    private static let lineLimit = 300

    // MARK: Text for the model

    /// The window's lines, up to the limit; with `find`, only those saying it.
    func text(find: String? = nil) -> String {
        var shown = lines
        if let find {
            let wanted = Elements.normal(find)
            shown = shown.filter { Elements.normal($0).contains(wanted) }
            guard !shown.isEmpty else { return "(Nothing in this window says “\(find)”.)" }
        }
        guard !shown.isEmpty else { return "(Nothing in this window can be read.)" }
        var used = 0
        let fitting = shown.prefix { line in
            used += line.count + 1
            return used <= Self.textLimit
        }
        var text = fitting.joined(separator: "\n")
        if fitting.count < shown.count {
            text += "\n(\(shown.count - fitting.count) more lines: use `find` to see the ones you need.)"
        } else if cut {
            text += "\n(The window goes on, but this is as far as it can be read at once.)"
        }
        return text
    }

    /// With the page before the browser's own buttons, so a long window is cut there.
    func pageFirst() -> WindowOutline {
        WindowOutline(items: items.filter(\.inPage) + items.filter { !$0.inPage }, cut: cut, pages: pages)
    }

    func says(_ text: String) -> Bool {
        let wanted = Elements.normal(text)
        return lines.contains { Elements.normal($0).contains(wanted) }
    }

    /// The one control `name` can mean, or why there isn't one.
    func control(named name: String) throws -> OutlineItem {
        let wanted = Elements.normal(name)
        guard !wanted.isEmpty else { throw HelperError("The name is empty.") }
        let ranked = items.compactMap { item in Self.rank(item, wanted).map { (item: item, rank: $0) } }
        let controls = ranked.filter { $0.item.isControl }
        guard let best = controls.map(\.rank).min() else {
            switch ranked.min(by: { $0.rank < $1.rank })?.item.kind {
            case .menu:
                throw HelperError(
                    "“\(name)” opens a menu, which would cover what the user is doing. That needs the window in front.")
            case .field:
                throw HelperError("“\(name)” is a field. Typing needs the window in front.")
            default:
                throw HelperError("There is no control named “\(name)” in that window. Use a name `look` shows.")
            }
        }
        let closest = controls.filter { $0.rank == best }.map(\.item)
        // One is the one, even scrolled so far away that it has no size.
        guard let index = closest.count == 1 ? 0 : SpokenName.single(closest.map(\.frame)) else {
            throw HelperError(
                "\(closest.count) controls are named “\(name)” in that window, so none was pressed. "
                    + "Telling them apart needs the window in front.")
        }
        let chosen = closest[index]
        if chosen.states.contains("disabled") { throw HelperError("“\(chosen.name)” is there, but disabled.") }
        return chosen
    }

    func hasNamedControl(_ name: String) -> Bool {
        let wanted = Elements.normal(name)
        return items.contains { $0.isControl && Self.rank($0, wanted) != nil }
    }

    private static func rank(_ item: OutlineItem, _ wanted: String) -> Int? {
        guard item.kind != .text, item.kind != .progress else { return nil }
        // A menu also goes by what is chosen in it.
        let names = item.names + (item.kind == .menu ? [item.value].compactMap { $0 } : [])
        return names.compactMap { SpokenName.rank(Elements.normal($0), wanted, isText: false) }.min()
    }

    // MARK: Reading

    private static let attributes = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute,
        kAXChildrenAttribute,
    ] + Elements.naming

    /// Roles pressed by name, in the words the model sees.
    private static let controls = [
        "AXButton": "button", "AXLink": "link", "AXCheckBox": "checkbox", "AXRadioButton": "option", "AXTab": "tab",
        "AXMenuItem": "menu item", "AXDisclosureTriangle": "disclosure",
    ]
    /// Parts of a window's frame that say nothing and hold only their own buttons.
    private static let skipped: Set<String> = ["AXScrollBar", "AXSplitter", "AXMenuBar", "AXGrowArea"]

    private struct Pending {
        let element: AXUIElement
        /// The control it is part of, among the items.
        let part: Int?
        let inPage: Bool
    }

    /// Reads `window`. Slow for a big page: never on the main thread.
    static func read(_ window: AXUIElement) -> WindowOutline {
        var items: [OutlineItem] = []
        // Controls named by the text inside them, having no name of their own.
        var bare: Set<Int> = []
        var pages: [AXUIElement] = []
        var pending = [Pending(element: window, part: nil, inPage: false)]
        var seen = 0
        let end = ContinuousClock.now + longestRead
        while let next = pending.popLast() {
            guard seen < mostElements, ContinuousClock.now < end else {
                return WindowOutline(items: named(items), cut: true, pages: pages)
            }
            seen += 1
            let about = AX.values(next.element, attributes)
            let role = about[0] as? String ?? ""
            let subrole = about[1] as? String
            // Never a password field, nor anything inside one.
            if role == "AXSecureTextField" || subrole == kAXSecureTextFieldSubrole || skipped.contains(role) { continue }
            let names = Elements.names(from: Array(about.suffix(Elements.naming.count)), role: role)
                .map(tidy).filter { !$0.isEmpty }
            var part = next.part
            if var item = item(role, subrole, names: names, value: about[9], inPage: next.inPage) {
                item.frame = AX.rect(about[2], about[3]) ?? .zero
                item.inPage = next.inPage
                item.element = next.element
                if (about[4] as? Bool) == false, item.kind != .text { item.states.append("disabled") }
                if item.kind == .text, let owner = next.part {
                    // A control's own label isn't said twice, and names one that has no other.
                    if bare.contains(owner) {
                        items[owner].names = [(items[owner].names + item.names).joined(separator: " ")]
                    } else if !items[owner].names.contains(where: { $0.contains(item.name) }) {
                        items.append(item)
                    }
                } else {
                    items.append(item)
                    if item.kind != .text { part = items.count - 1 }
                    if names.isEmpty { bare.insert(items.count - 1) }
                }
                // What is inside a field is its contents, already read.
                if item.kind == .field || item.kind == .progress { continue }
            }
            if role == "AXWebArea" { pages.append(next.element) }
            let inPage = next.inPage || role == "AXWebArea"
            pending += (about[5] as? [AXUIElement] ?? []).reversed()
                .map { Pending(element: $0, part: part, inPage: inPage) }
        }
        return WindowOutline(items: named(items), pages: pages)
    }

    /// Without the controls nothing names: they can't be asked for.
    private static func named(_ items: [OutlineItem]) -> [OutlineItem] {
        items.compactMap { item in
            var item = item
            if item.names.isEmpty, item.kind == .text || item.isControl { return nil }
            item.names = item.names.map { Controller.clip($0, lineLimit) }
            return item
        }
    }

    private static func item(
        _ role: String, _ subrole: String?, names: [String], value: CFTypeRef?, inPage: Bool
    ) -> OutlineItem? {
        let held = (value as? String).map(tidy).flatMap { $0.isEmpty ? nil : Controller.clip($0, lineLimit) }
        if Elements.fields.contains(role) {
            return OutlineItem(kind: .field, names: names, value: held)
        }
        switch role {
        case "AXStaticText":
            return names.isEmpty ? nil : OutlineItem(kind: .text, names: [names[0]])
        // A page's own menu opens within the page, unless it is a list to choose from.
        case "AXPopUpButton" where inPage && held == nil:
            return OutlineItem(kind: .control("button"), names: names)
        case "AXPopUpButton", "AXMenuButton":
            return OutlineItem(kind: .menu, names: names.filter { $0 != held }, value: held)
        case "AXProgressIndicator":
            let done = (value as? NSNumber).map { $0.doubleValue }
            return OutlineItem(kind: .progress, names: names, value: done.map(percent))
        default:
            guard let word = controls[role] else { return nil }
            let isTab = subrole == "AXTabButton"
            var item = OutlineItem(kind: .control(isTab ? "tab" : word), names: names)
            if let state = (value as? NSNumber)?.intValue {
                switch role {
                case "AXCheckBox": item.states = [["off", "on", "mixed"][min(2, max(0, state))]]
                case "AXRadioButton", "AXTab": if state == 1 { item.states = ["selected"] }
                default: break
                }
            }
            return item
        }
    }

    /// A progress bar counts to 1 or to 100.
    private static func percent(_ value: Double) -> String {
        "\(Int((value <= 1 ? value * 100 : value).rounded()))%"
    }

    /// On one line, without the marks web pages use for spacing and icons.
    private static func tidy(_ text: String) -> String {
        text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            .trimmingCharacters(in: CharacterSet(charactersIn: "\u{200B}\u{FEFF}\u{FFFC} "))
    }

    // MARK: Self-test

    /// Part of `Groot --self-test`: everything but the reading itself.
    static func selfTest() -> Bool {
        func button(_ name: String, y: CGFloat, states: [String] = []) -> OutlineItem {
            OutlineItem(
                kind: .control("button"), names: [name], states: states, frame: CGRect(x: 0, y: y, width: 80, height: 20))
        }
        let window = WindowOutline(items: [
            OutlineItem(kind: .text, names: ["Quarterly report"]),
            button("Next", y: 0), button("Delete", y: 40), button("Delete", y: 80),
            button("Export", y: 120, states: ["disabled"]),
            OutlineItem(kind: .control("checkbox"), names: ["Weekly"], states: ["on"]),
            OutlineItem(kind: .control("link"), names: ["Older posts"], frame: CGRect(x: 0, y: 900, width: 80, height: 0)),
            OutlineItem(kind: .field, names: ["To"], value: "ariel"),
            OutlineItem(kind: .menu, names: ["Format"], value: "PDF"),
            OutlineItem(kind: .progress, names: [], value: percent(0.45)),
        ])
        func pressed(_ name: String) -> String {
            do { return try window.control(named: name).name } catch {
                return (error as? HelperError)?.description ?? "\(error)"
            }
        }
        let long = WindowOutline(items: (0..<900).map { OutlineItem(kind: .text, names: ["Row \($0)"]) })
        let checks: [(String, Bool)] = [
            ("lines say what each thing is", window.lines == [
                "Quarterly report", "[button] Next", "[button] Delete", "[button] Delete", "[button, disabled] Export",
                "[checkbox, on] Weekly", "[link] Older posts", "[field] To: “ariel”", "[menu] Format: PDF", "[progress] 45%",
            ]),
            ("a control by its name", pressed("next") == "Next"),
            ("one far down the page", pressed("older posts") == "Older posts"),
            ("two by one name are neither", pressed("Delete").hasPrefix("2 controls are named “Delete”")),
            ("a disabled one is not pressed", pressed("Export").hasSuffix("but disabled.")),
            ("text is not a control", pressed("Quarterly report").hasPrefix("There is no control named")),
            ("a field needs the front", pressed("To").contains("Typing needs the window in front")),
            ("a menu needs the front", pressed("Format").contains("opens a menu")),
            ("a menu goes by its choice", pressed("PDF").contains("opens a menu")),
            ("only the lines asked for", window.text(find: "WEEKLY") == "[checkbox, on] Weekly"),
            ("nothing found is said", window.text(find: "invoice") == "(Nothing in this window says “invoice”.)"),
            ("a long window is cut", long.text().hasSuffix("use `find` to see the ones you need.)")
                && long.text().count < textLimit + 100),
            ("a page apart from its browser", WindowOutline(items: [
                button("Back", y: 0), OutlineItem(kind: .text, names: ["Hello"], inPage: true),
            ]).lines(pageOnly: true) == ["Hello"]),
            ("a browser's page comes first", WindowOutline(items: [
                button("Back", y: 0), OutlineItem(kind: .text, names: ["Hello"], inPage: true),
            ]).pageFirst().lines == ["Hello", "[button] Back"]),
            ("what a window says", window.says("weekly") && !window.says("monthly")),
            ("a bar to 100", percent(45) == "45%"),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") outline: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}

/// Whether other windows leave any of a window to be seen.
enum Covering {
    /// How finely a window is looked over: a strip thinner than this part of
    /// it doesn't count as seen.
    private static let steps = 24

    /// Whether the windows in front cover all of `frame` between them.
    static func hides(_ frame: CGRect, behind others: [CGRect]) -> Bool {
        let over = others.filter { $0.intersects(frame) }
        if over.contains(where: { $0.contains(frame) }) { return true }
        guard !over.isEmpty else { return false }
        for row in 0..<steps {
            for column in 0..<steps {
                let point = CGPoint(
                    x: frame.minX + frame.width * (CGFloat(column) + 0.5) / CGFloat(steps),
                    y: frame.minY + frame.height * (CGFloat(row) + 0.5) / CGFloat(steps))
                if !over.contains(where: { $0.contains(point) }) { return false }
            }
        }
        return true
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let window = CGRect(x: 100, y: 100, width: 800, height: 600)
        let left = CGRect(x: 0, y: 0, width: 500, height: 900), right = CGRect(x: 500, y: 0, width: 600, height: 900)
        let checks = [
            ("nothing in front", !hides(window, behind: [])),
            ("one window over all of it", hides(window, behind: [CGRect(x: 0, y: 0, width: 1512, height: 982)])),
            ("two that cover it together", hides(window, behind: [left, right])),
            ("half of it is still seen", !hides(window, behind: [left])),
            ("a window somewhere else", !hides(window, behind: [CGRect(x: 1000, y: 0, width: 300, height: 900)])),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") covering: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
