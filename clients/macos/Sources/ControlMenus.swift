// The menu bar of the app in front, through Accessibility.
//
// The menu bar belongs to no app window, and it ignores clicks posted to an
// app, so its menus are pressed instead. Its Window menu also reaches what
// nothing else does: Accessibility lists only the windows of the desktop that
// is showing, but an app's Window menu names all of them, and choosing one
// switches to its desktop.

import AppKit
import ApplicationServices

@MainActor
enum MenuBar {
    /// The menu of `pid` whose name in the menu bar is at `point`. Every display
    /// shows the same menu bar, but Accessibility places it on one of them.
    static func item(at point: CGPoint, of pid: pid_t) -> AXUIElement? {
        let displays = Display.all()
        return items(of: pid).first { covers($0, point, displays) }
    }

    private static func covers(_ item: AXUIElement, _ point: CGPoint, _ displays: [Display]) -> Bool {
        guard let clicked = displays.first(where: { $0.bounds.contains(point) }), let frame = AX.frame(item),
            let home = Display.most(of: frame, in: displays)
        else { return false }
        return frame.contains(
            CGPoint(
                x: point.x - clicked.bounds.minX + home.bounds.minX,
                y: point.y - clicked.bounds.minY + home.bounds.minY))
    }

    /// An icon at the right of the menu bar, which belongs to its own app.
    struct StatusIcon {
        let element: AXUIElement
        let app: NSRunningApplication
        /// What to call it: its app's name, or, of several, what it says it is.
        let name: String
        /// The text it shows or describes itself with ("15%"), if any.
        let text: String
    }

    /// The status icons of every app Groot may work in, whether or not the menu
    /// bar is showing (it hides in full screen).
    static func statusIcons() -> [StatusIcon] {
        NSWorkspace.shared.runningApplications.flatMap { app -> [StatusIcon] in
            guard app.activationPolicy != .prohibited, app.processIdentifier != getpid(),
                ControlRules.app(app.bundleIdentifier ?? "") == .allow
            else { return [] }
            let element = AXUIElementCreateApplication(app.processIdentifier)
            // Dozens of apps are asked: one that is stuck must not hold up the rest.
            AXUIElementSetMessagingTimeout(element, 0.2)
            let icons = AX.element(element, kAXExtrasMenuBarAttribute).map(AX.children) ?? []
            return icons.map { icon in
                let text = [kAXTitleAttribute, kAXDescriptionAttribute].lazy
                    .compactMap { AX.string(icon, $0) }.first { !$0.isEmpty } ?? ""
                let own = app.localizedName ?? ""
                return StatusIcon(element: icon, app: app, name: icons.count > 1 && !text.isEmpty ? text : own, text: text)
            }
        }
    }

    static func statusIcon(at point: CGPoint) -> StatusIcon? {
        let displays = Display.all()
        // Only a point in the menu bar can be on one: no need to ask every app.
        guard isInBar(point, displays: displays.map(\.bounds)) else { return nil }
        return statusIcons().first { covers($0.element, point, displays) }
    }

    /// The one icon `name` can mean, by its name or the text it shows.
    static func statusIcon(named name: String) -> StatusIcon? {
        let icons = statusIcons()
        return MenuNames.statusIcon(name, in: icons.map { [$0.name, $0.text] }).map { icons[$0] }
    }

    /// Whether `point` is in the strip at the top of a display that the menu bar has.
    nonisolated static func isInBar(_ point: CGPoint, displays: [CGRect]) -> Bool {
        displays.contains { $0.contains(point) && point.y < $0.minY + 40 }
    }

    /// The menu of `pid` called `name`: "File", "Apple menu".
    static func item(named name: String, of pid: pid_t) -> AXUIElement? {
        items(of: pid).first { MenuNames.isMenu(title($0), called: name) }
    }

    /// Opens a menu. False when it did not open.
    static func open(_ item: AXUIElement, of pid: pid_t) async throws -> Bool {
        guard press(item) else { return false }
        for _ in 0..<20 {
            if openMenu(of: pid) != nil { return true }
            try await Task.sleep(for: .milliseconds(30))
        }
        return false
    }

    /// The menu or pop-up `pid` has open, on top of its windows.
    static func openMenu(of pid: pid_t) -> ControlWindow? {
        ControlWindow.visible().first { $0.pid == pid && $0.layer > 0 }
    }

    /// Chooses a window called `name` in the app's Window menu, which brings it
    /// forward from whatever desktop it is on. False when the menu has none.
    static func chooseWindow(_ name: String, of pid: pid_t) -> Bool {
        let menus = items(of: pid)
        // Whatever the language, it comes last but for Help.
        guard let menu = menus.last(where: { title($0) == "Window" }) ?? menus.dropLast().last,
            let list = AX.children(menu).first
        else { return false }
        // The windows are at the bottom, below the menu's commands.
        let entries = Array(AX.children(list).reversed())
        let ranks = entries.map { MenuNames.rank(title($0), window: name) }
        guard let best = ranks.compactMap({ $0 }).min(), let index = ranks.firstIndex(of: best) else { return false }
        return press(entries[index])
    }

    /// Presses a menu, an item in one or a window's button. An app busy showing what the press
    /// opened answers only afterwards: no answer in time is not a no.
    static func press(_ item: AXUIElement) -> Bool {
        AXUIElementSetMessagingTimeout(item, 0.3)
        return [.success, .cannotComplete].contains(AXUIElementPerformAction(item, kAXPressAction as CFString))
    }

    static func title(_ element: AXUIElement) -> String { AX.string(element, kAXTitleAttribute) ?? "" }

    private static func items(of pid: pid_t) -> [AXUIElement] {
        AX.element(AXUIElementCreateApplication(pid), kAXMenuBarAttribute).map(AX.children) ?? []
    }
}

/// Which menu, or window in the Window menu, a name means.
@MainActor
enum MenuNames {
    /// "Apple menu" and "apple" are the menu "Apple"; "Edit" is not "Editor".
    static func isMenu(_ title: String, called name: String) -> Bool {
        let title = Elements.normal(title), name = Elements.normal(name)
        return !title.isEmpty && (name == title || name == title + " menu")
    }

    /// Which icon `name` means, each given by its names; nil for none or several.
    static func statusIcon(_ name: String, in icons: [[String]]) -> Int? {
        let wanted = Elements.normal(name)
        guard !wanted.isEmpty else { return nil }
        let ranks = icons.map { names in
            names.compactMap { SpokenName.rank(Elements.normal($0), wanted, isText: false) }.min()
        }
        guard let best = ranks.compactMap({ $0 }).min(), ranks.filter({ $0 == best }).count == 1 else { return nil }
        return ranks.firstIndex(of: best)
    }

    /// How well a Window menu entry answers to a window's title, lower being
    /// better, or nil: some apps cut long titles, or leave their own name off.
    static func rank(_ entry: String, window: String) -> Int? {
        let entry = Elements.normal(entry), window = Elements.normal(window)
        if entry == window { return entry.isEmpty ? nil : 0 }
        guard min(entry.count, window.count) >= 4, entry.hasPrefix(window) || window.hasPrefix(entry) else {
            return nil
        }
        return 1
    }

    /// Whether a window's title is the one asked for: any part of it, and as
    /// the window list gives it, cut short with "…".
    static func isWindow(_ title: String, called name: String) -> Bool {
        let name = Elements.normal(name)
        return !name.isEmpty && Elements.normal(title).contains(name)
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let icons = [["TokenBar", "15%"], ["Wi-Fi, connected", "Wi-Fi, connected"], ["Raycast", ""], ["Raycast", ""]]
        let display = [CGRect(x: 0, y: 0, width: 1800, height: 1169)]
        let checks = [
            ("a status icon by its app", statusIcon("tokenbar", in: icons) == 0),
            ("a status icon by how its text starts", statusIcon("Wi-Fi", in: icons) == 1),
            ("not one of several", statusIcon("Raycast", in: icons) == nil),
            ("no such status icon", statusIcon("Battery", in: icons) == nil),
            ("the top edge is the menu bar", MenuBar.isInBar(CGPoint(x: 780, y: 0), displays: display)),
            ("further down is not", !MenuBar.isInBar(CGPoint(x: 780, y: 60), displays: display)),
            ("the Apple menu", isMenu("Apple", called: "Apple menu")),
            ("a menu by its name", isMenu("File", called: "file")),
            ("not another menu", !isMenu("Editor", called: "Edit")),
            ("a window's exact title", rank("groot — .env", window: "groot — .env") == 0),
            ("the menu leaves the app's name off", rank("Inbox (3)", window: "Inbox (3) - Google Chrome") == 1),
            ("a command is not a window", rank("Zoom", window: "Zoning plan") == nil),
            ("too short to tell", rank("Fi", window: "Finder settings") == nil),
            ("an empty entry", rank("", window: "") == nil),
            ("a title the list cut short", isWindow("Domains to renew this month - Mail", called: "Domains to renew…")),
            ("another window", !isWindow("Inbox", called: "Sent")),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") menu: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
