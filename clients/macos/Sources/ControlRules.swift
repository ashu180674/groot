// What Groot may do on this Mac during a task, decided here in code so nothing
// on the screen can talk the model past it. Some apps are off limits entirely
// (and hidden from its screenshots), password fields are never typed into, and
// a click on a Send/Buy/Delete-style button or a Return that sends a message
// waits for the user to say yes.

import Foundation

enum ControlDecision: Equatable {
    case allow
    /// Ask the user first; the text says what would happen.
    case confirm(String)
    case refuse(String)
}

/// What is under one end of a click or drag: the button's label and its app.
struct Spot {
    let label: String?
    let app: String
    let bundleID: String
}

enum ControlRules {
    static let passwordManagers: Set<String> = [
        "com.apple.keychainaccess", "com.apple.Passwords", "com.1password.1password",
        "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.lastpass.LastPass",
        "com.dashlane.dashlanephonefinal", "in.sinew.Enpass-Desktop", "com.keepassxc.keepassxc",
    ]
    /// Settings that change the Mac itself, and Groot's own helper.
    static let system: Set<String> = [
        "com.apple.systempreferences", "com.apple.SystemSettings", "com.apple.ActivityMonitor",
        "local.groot.helper",
    ]
    /// Never controlled and never shown to the model.
    static let offLimits = FillRules.terminals.union(passwordManagers).union(system)

    /// Apps where Return sends what was typed to other people.
    static let sendingApps: Set<String> = [
        "com.apple.MobileSMS", "com.apple.mail", "com.microsoft.Outlook", "com.tinyspeck.slackmacgap",
        "net.whatsapp.WhatsApp", "desktop.WhatsApp", "ru.keepcoder.Telegram", "com.tdesktop.Telegram",
        "com.hnc.Discord", "com.microsoft.teams2", "org.whispersystems.signal-desktop", "com.facebook.archon",
    ]

    private static let finder = "com.apple.finder"

    /// Words on a button that commit something to other people or can't be undone.
    private static let committing =
        #"\b(send|submit|post|publish|tweet|pay|buy|purchase|place order|checkout|check out|"#
        + #"order now|delete|remove|erase|trash|transfer|book|subscribe|confirm|sign out|log out|"#
        + #"shut down|restart|force quit)\b"#
    /// More of them, for a press the user can't see coming and stop.
    private static let committingUnseen =
        #"\b(accept|agree|allow|approve|apply|authori[sz]e|call|cancel \w+|close account|decline|deploy|"#
        + #"disable|discard|donate|empty|end (call|meeting)|enroll?|follow|grant|install|invite|join|leave|"#
        + #"merge|overwrite|quit|reject|release|replace|reset|revoke|rsvp|run|share|sign|"#
        + #"trial|unfollow|uninstall|unsubscribe|upgrade|upload)\b"#
    /// Longer labels are content (a video title), not a button's action.
    private static let buttonWords = 4

    /// Shortcuts that log out, lock or force-quit.
    private static let blockedShortcuts: [Set<String>] = [
        ["command", "shift", "q"], ["command", "option", "shift", "q"], ["command", "control", "q"],
        ["command", "option", "escape"],
    ]

    static func app(_ bundleID: String) -> ControlDecision {
        if FillRules.terminals.contains(bundleID) { return .refuse("Groot doesn't control terminals.") }
        if passwordManagers.contains(bundleID) { return .refuse("Groot doesn't control password managers.") }
        if system.contains(bundleID) { return .refuse("Groot doesn't control System Settings or itself.") }
        return .allow
    }

    static func click(_ spot: Spot) -> ControlDecision { press(spot, doing: "Click") }

    /// A click by name alone, with no position anyone chose: asks when either
    /// what is under it or the name itself says it commits to something.
    static func click(_ spot: Spot, byName name: String) -> ControlDecision {
        let seen = click(spot)
        return seen == .allow ? click(Spot(label: name, app: spot.app, bundleID: spot.bundleID)) : seen
    }

    /// A press in a window behind the others, which nobody is watching: asks
    /// about more words, and about a button however long its label is. A
    /// link's long label is still content (the subject of a mail).
    static func pressUnseen(_ spot: Spot, isButton: Bool) -> ControlDecision {
        if case .refuse = app(spot.bundleID) { return app(spot.bundleID) }
        let label = spot.label?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard isButton || label.split(whereSeparator: \.isWhitespace).count <= buttonWords,
            [committing, committingUnseen].contains(where: {
                label.range(of: $0, options: [.regularExpression, .caseInsensitive]) != nil
            })
        else { return .allow }
        return .confirm("Press “\(label)” in \(spot.app)")
    }

    /// A drag can press a button where it starts and drop onto one where it
    /// ends (a file onto Trash), so both ends are checked like a click.
    static func drag(from start: Spot, to end: Spot) -> ControlDecision {
        let ends = [press(start, doing: "Drag from"), press(end, doing: "Drag onto")]
        for decision in ends { if case .refuse = decision { return decision } }
        return ends.first { $0 != .allow } ?? .allow
    }

    private static func press(_ spot: Spot, doing action: String) -> ControlDecision {
        if case .refuse = app(spot.bundleID) { return app(spot.bundleID) }
        guard let label = spot.label?.trimmingCharacters(in: .whitespacesAndNewlines), !label.isEmpty,
            label.split(whereSeparator: \.isWhitespace).count <= buttonWords,
            label.range(of: committing, options: [.regularExpression, .caseInsensitive]) != nil
        else { return .allow }
        return .confirm("\(action) “\(label)” in \(spot.app)")
    }

    static func type(role: String, subrole: String?, bundleID: String) -> ControlDecision {
        if case .refuse = app(bundleID) { return app(bundleID) }
        if role == "AXSecureTextField" || subrole == "AXSecureTextField" {
            return .refuse("Groot doesn't type into password fields.")
        }
        return .allow
    }

    static func key(_ key: String, modifiers: Set<String>, app: String, bundleID: String) -> ControlDecision {
        if case .refuse = self.app(bundleID) { return self.app(bundleID) }
        if blockedShortcuts.contains(modifiers.union([key])) {
            return .refuse("Groot doesn't log out, lock or force-quit.")
        }
        if key == "return", sendingApps.contains(bundleID) {
            return .confirm("Press Return in \(app), which may send a message")
        }
        let shortcut = modifiers.union([key])
        // Quitting (apps ask about unsaved work themselves) and moving to the
        // Bin (put back with ⌘Z) are undoable; emptying the Bin is not.
        if bundleID == finder {
            if shortcut == ["command", "shift", "delete"] || shortcut == ["command", "option", "shift", "delete"] {
                return .confirm("Empty the Bin in Finder")
            }
        }
        return .allow
    }

    /// Part of `Groot --self-test`: the rules above, checked without any app.
    static func selfTest() -> Bool {
        let canvas = Spot(label: "Excalidraw canvas", app: "Chrome", bundleID: "com.google.Chrome")
        let cases: [(String, ControlDecision, ControlDecision)] = [
            ("terminal app", app("com.apple.Terminal"), .refuse("Groot doesn't control terminals.")),
            ("1Password", app("com.1password.1password"), .refuse("Groot doesn't control password managers.")),
            ("Chrome", app("com.google.Chrome"), .allow),
            ("Send button", click(Spot(label: "Send", app: "Mail", bundleID: "com.apple.mail")),
             .confirm("Click “Send” in Mail")),
            ("Place order", click(Spot(label: "Place order", app: "Safari", bundleID: "com.apple.Safari")),
             .confirm("Click “Place order” in Safari")),
            ("video title", click(Spot(label: "Send Me On My Way (Official Video) - Rusted Root",
                                        app: "Chrome", bundleID: "com.google.Chrome")), .allow),
            ("Shut Down in the Apple menu", click(Spot(label: "Shut Down…", app: "Finder", bundleID: "com.apple.finder")),
             .confirm("Click “Shut Down…” in Finder")),
            ("Restart in the Apple menu", click(Spot(label: "Restart…", app: "Finder", bundleID: "com.apple.finder")),
             .confirm("Click “Restart…” in Finder")),
            ("Force Quit an app", click(Spot(label: "Force Quit Zen", app: "Zen", bundleID: "app.zen-browser.zen")),
             .confirm("Click “Force Quit Zen” in Zen")),
            ("Sleep in the Apple menu", click(Spot(label: "Sleep", app: "Finder", bundleID: "com.apple.finder")), .allow),
            ("play button", click(Spot(label: "Play", app: "Chrome", bundleID: "com.google.Chrome")), .allow),
            ("resend is not send", click(Spot(label: "Sender", app: "Mail", bundleID: "com.apple.mail")), .allow),
            ("Send by name, unlabelled", click(Spot(label: nil, app: "Mail", bundleID: "com.apple.mail"), byName: "send"),
             .confirm("Click “send” in Mail")),
            ("Delete under another name", click(Spot(label: "Delete", app: "Mail", bundleID: "com.apple.mail"),
                                                byName: "bin"), .confirm("Click “Delete” in Mail")),
            ("Reply by name", click(Spot(label: "Reply", app: "Mail", bundleID: "com.apple.mail"), byName: "reply"),
             .allow),
            ("Merge, unseen", pressUnseen(Spot(label: "Merge pull request", app: "Chrome", bundleID: "com.google.Chrome"),
                                          isButton: true), .confirm("Press “Merge pull request” in Chrome")),
            ("a long button, unseen", pressUnseen(Spot(label: "Yes, send it to all of the guests", app: "Calendar",
                                                       bundleID: "com.apple.iCal"), isButton: true),
             .confirm("Press “Yes, send it to all of the guests” in Calendar")),
            ("a long link, unseen", pressUnseen(Spot(label: "Please confirm your booking for Friday", app: "Chrome",
                                                     bundleID: "com.google.Chrome"), isButton: false), .allow),
            ("Next, unseen", pressUnseen(Spot(label: "Next", app: "Chrome", bundleID: "com.google.Chrome"),
                                         isButton: true), .allow),
            ("Cancel, unseen", pressUnseen(Spot(label: "Cancel", app: "Chrome", bundleID: "com.google.Chrome"),
                                           isButton: true), .allow),
            ("Cancel plan, unseen", pressUnseen(Spot(label: "Cancel plan", app: "Chrome", bundleID: "com.google.Chrome"),
                                                isButton: true), .confirm("Press “Cancel plan” in Chrome")),
            ("a terminal, unseen", pressUnseen(Spot(label: "OK", app: "Terminal", bundleID: "com.apple.Terminal"),
                                               isButton: true), .refuse("Groot doesn't control terminals.")),
            ("password field", type(role: "AXTextField", subrole: "AXSecureTextField", bundleID: "com.apple.Safari"),
             .refuse("Groot doesn't type into password fields.")),
            ("search field", type(role: "AXTextField", subrole: nil, bundleID: "com.google.Chrome"), .allow),
            ("log out", key("q", modifiers: ["command", "shift"], app: "Finder", bundleID: "com.apple.finder"),
             .refuse("Groot doesn't log out, lock or force-quit.")),
            ("lock", key("q", modifiers: ["command", "control"], app: "Finder", bundleID: "com.apple.finder"),
             .refuse("Groot doesn't log out, lock or force-quit.")),
            ("return in Messages", key("return", modifiers: [], app: "Messages", bundleID: "com.apple.MobileSMS"),
             .confirm("Press Return in Messages, which may send a message")),
            ("return in Chrome", key("return", modifiers: [], app: "Chrome", bundleID: "com.google.Chrome"), .allow),
            ("command+l", key("l", modifiers: ["command"], app: "Chrome", bundleID: "com.google.Chrome"), .allow),
            ("quit", key("q", modifiers: ["command"], app: "Pages", bundleID: "com.apple.iWork.Pages"),
             .allow),
            ("to the Bin", key("delete", modifiers: ["command"], app: "Finder", bundleID: "com.apple.finder"),
             .allow),
            ("empty the Bin", key("delete", modifiers: ["command", "shift"], app: "Finder", bundleID: "com.apple.finder"),
             .confirm("Empty the Bin in Finder")),
            ("empty the Bin at once", key("delete", modifiers: ["command", "option", "shift"], app: "Finder",
                                          bundleID: "com.apple.finder"), .confirm("Empty the Bin in Finder")),
            ("delete a character", key("delete", modifiers: [], app: "Finder", bundleID: "com.apple.finder"), .allow),
            ("command+delete in a text editor", key("delete", modifiers: ["command"], app: "TextEdit",
                                                    bundleID: "com.apple.TextEdit"), .allow),
            ("stroke on a canvas", drag(from: canvas, to: canvas), .allow),
            ("file onto Trash", drag(from: Spot(label: "Notes.txt", app: "Finder", bundleID: "com.apple.finder"),
                                     to: Spot(label: "Trash", app: "Dock", bundleID: "com.apple.dock")),
             .confirm("Drag onto “Trash” in Dock")),
            ("from a Delete button", drag(from: Spot(label: "Delete", app: "Chrome", bundleID: "com.google.Chrome"),
                                          to: canvas), .confirm("Drag from “Delete” in Chrome")),
            ("into a terminal", drag(from: canvas, to: Spot(label: nil, app: "Terminal", bundleID: "com.apple.Terminal")),
             .refuse("Groot doesn't control terminals.")),
        ]
        var passed = true
        for (name, got, expected) in cases {
            let ok = got == expected
            passed = passed && ok
            print("\(ok ? "ok  " : "FAIL") control: \(name): \(got)")
        }
        return passed
    }
}
