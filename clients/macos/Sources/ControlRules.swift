// What Groot may do on this Mac during a task, decided here in code so nothing
// on the screen can talk the model past it. Some apps are off limits entirely
// (and hidden from its screenshots), password fields are never typed into, and
// a click on a Send/Buy/Delete-style button or a Return that sends a message
// waits for the user to say yes, unless they just have (Consent.swift).

import Foundation

/// What a step commits to. A yes is a yes to one kind only.
enum Commit: Equatable {
    /// Something goes out to other people, or to a site.
    case send
    case remove
    /// Money, a booking, or a "Confirm" that may be either.
    case pay
    /// The Mac itself, or being signed in.
    case system

    /// Words on a button that commit to this kind.
    private var pattern: String {
        let words = switch self {
        case .send: "send|submit|post|publish|tweet"
        case .remove: "delete|remove|erase|trash"
        case .pay: "pay|buy|purchase|place order|checkout|check out|order now|transfer|book|subscribe|confirm"
        case .system: "sign out|log out|shut down|restart|force quit"
        }
        return #"\b(?:"# + words + #")\b"#
    }

    /// The same words one by one, as a spoken "delete it" has them.
    var verbs: Set<String> {
        switch self {
        case .send: ["send", "submit", "post", "publish", "tweet"]
        case .remove: ["delete", "remove", "erase", "trash"]
        case .pay: ["pay", "buy", "purchase", "place", "order", "checkout", "transfer", "book", "subscribe"]
        case .system: ["sign", "log", "out", "shut", "down", "restart", "force", "quit"]
        }
    }

    private func named(in label: String) -> Bool {
        label.range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil
    }

    /// What pressing a button labelled `label` commits to: the gravest thing it names.
    init?(label: String) {
        guard let found = [Commit.pay, .system, .remove, .send].first(where: { $0.named(in: label) })
        else { return nil }
        self = found.weighed(by: label)
    }

    /// What a card the model wrote ("Send 'Delete the old one' to Ariel") asks
    /// about: what it starts by doing, never something it only names ("Go to
    /// checkout", "Save the post as a draft"). Nil leaves the step's own check to ask.
    init?(card: String) {
        if let label = Self.pressed(by: card) {
            self.init(label: label)
            return
        }
        let own = Self.unquoted(card)
        let starts = { (does: String) in
            own.range(of: #"^\W*(?:"# + does + #")\b"#, options: [.regularExpression, .caseInsensitive]) != nil
        }
        // "The order", but not "the order number" or "the order form".
        let money =
            #"(?:send|submit|make|confirm|complete|finish) (?:(?:the|my|your|this|an?) )?"#
            + #"(?:payments?|orders?|purchase|money|funds|donation|booking)"#
            + #"(?=\W*$|\s*[,.;]|\s+(?:to|on|in|for|with|from|of|via|at|now|and)\b)"#
        if starts(money + #"|pay|buy|purchase|book|order|subscribe|transfer|donate|check ?out|place (?:\w+ ){0,3}orders?"#) {
            self = .pay
        } else if starts("sign out|log out|shut down|restart|force quit") {
            self = .system
        } else if starts("delete|remove|erase|trash|empty") {
            self = .remove
        } else if starts("send|submit|post|publish|tweet|reply|respond|message|email|text|forward")
            || starts(#"(?:press|hit) (?:return|enter)\b.*\b(?:send|submit|post)"#)
        {
            self = .send
        } else {
            return nil
        }
    }

    /// The button a card says it presses: "Click “Send” in Mail", "Click Send",
    /// "Press the buy button".
    private static func pressed(by card: String) -> String? {
        let acts = #/^\s*(?:click|press|tap|hit|choose|select)\s+(?!return\b|enter\b)(?:on\s+)?(?:the\s+)?/#
        guard let act = card.firstMatch(of: acts.ignoresCase())
        else { return nil }
        let rest = card[act.range.upperBound...]
        if let quoted = rest.prefixMatch(of: #/[“"'‘]([^”"'’]+)[”"'’]/#) { return String(quoted.1) }
        if let button = rest.prefixMatch(of: #/(\w+(?: \w+){0,2}) button\b/#) { return String(button.1) }
        return rest.prefixMatch(of: #/([A-Z]\w*(?: \w+){0,2}?)(?=\W*$| in | on | at |[,.])/#).map { String($0.1) }
    }

    /// A card without the text it quotes.
    static func unquoted(_ card: String) -> String {
        card.replacingOccurrences(
            of: #"“[^”]*”|"[^"]*"|(?<!\w)['‘].*?['’](?!\w)"#, with: " ", options: .regularExpression)
    }

    /// Sending money or an order is paying: "Submit payment", "Submit the order".
    private func weighed(by label: String) -> Commit {
        let money = #"\b(?:payments?|orders?|money|funds|donation)\b"#
        return self == .send && label.range(of: money, options: [.regularExpression, .caseInsensitive]) != nil ? .pay : self
    }
}

enum ControlDecision: Equatable {
    case allow
    /// Ask the user first; the text says what would happen, and the kind what
    /// it commits to.
    case confirm(String, Commit)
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

    /// Status icons that may be opened and read, but whose panels change the Mac
    /// itself (Wi-Fi, Bluetooth, Focus).
    static let lookOnly: Set<String> = ["com.apple.controlcenter", "com.apple.systemuiserver"]

    /// What a status icon opened, clicked in: like any app, but for the Mac's own.
    static func statusPanel(_ bundleID: String) -> ControlDecision {
        lookOnly.contains(bundleID) ? .refuse("Groot doesn't change settings in the Mac's status icons.") : app(bundleID)
    }

    private static let finder = "com.apple.finder"
    private static let mail = "com.apple.mail"

    /// Words on a button, beside those of `Commit`, that ask first for a press the
    /// user can't see coming and stop.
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

    /// Asking an app to quit, as its own Quit does: it still asks about unsaved work.
    static func quit(_ bundleID: String) -> ControlDecision {
        bundleID == finder ? .refuse("Finder is always running: close its windows instead.") : app(bundleID)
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
        guard isButton || label.split(whereSeparator: \.isWhitespace).count <= buttonWords else { return .allow }
        let unseen = label.range(of: committingUnseen, options: [.regularExpression, .caseInsensitive]) != nil
        // A word of no kind counts as the gravest: no yes to anything else covers it.
        guard let commit = Commit(label: label) ?? (unseen ? .pay : nil) else { return .allow }
        return .confirm("Press “\(label)” in \(spot.app)", commit)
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
            let commit = Commit(label: label)
        else { return .allow }
        return .confirm("\(action) “\(label)” in \(spot.app)", commit)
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
            return .confirm("Press Return in \(app), which may send a message", .send)
        }
        let shortcut = modifiers.union([key])
        if bundleID == mail, shortcut == ["command", "shift", "d"] {
            return .confirm("Send the message in \(app)", .send)
        }
        // Quitting (apps ask about unsaved work themselves) and moving to the
        // Bin (put back with ⌘Z) are undoable; emptying the Bin, or deleting past it, is not.
        if bundleID == finder {
            if shortcut == ["command", "shift", "delete"] || shortcut == ["command", "option", "shift", "delete"] {
                return .confirm("Empty the Bin in Finder", .remove)
            }
            if shortcut == ["command", "option", "delete"] {
                return .confirm("Delete the selected files for good in Finder", .remove)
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
            ("Control Centre's panel", statusPanel("com.apple.controlcenter"),
             .refuse("Groot doesn't change settings in the Mac's status icons.")),
            ("another status icon's panel", statusPanel("com.local.tokenbar"), .allow),
            ("a password manager's panel", statusPanel("com.1password.1password"),
             .refuse("Groot doesn't control password managers.")),
            ("Send button", click(Spot(label: "Send", app: "Mail", bundleID: "com.apple.mail")),
             .confirm("Click “Send” in Mail", .send)),
            ("Place order", click(Spot(label: "Place order", app: "Safari", bundleID: "com.apple.Safari")),
             .confirm("Click “Place order” in Safari", .pay)),
            ("video title", click(Spot(label: "Send Me On My Way (Official Video) - Rusted Root",
                                        app: "Chrome", bundleID: "com.google.Chrome")), .allow),
            ("Shut Down in the Apple menu", click(Spot(label: "Shut Down…", app: "Finder", bundleID: "com.apple.finder")),
             .confirm("Click “Shut Down…” in Finder", .system)),
            ("Restart in the Apple menu", click(Spot(label: "Restart…", app: "Finder", bundleID: "com.apple.finder")),
             .confirm("Click “Restart…” in Finder", .system)),
            ("Force Quit an app", click(Spot(label: "Force Quit Zen", app: "Zen", bundleID: "app.zen-browser.zen")),
             .confirm("Click “Force Quit Zen” in Zen", .system)),
            ("Sleep in the Apple menu", click(Spot(label: "Sleep", app: "Finder", bundleID: "com.apple.finder")), .allow),
            ("play button", click(Spot(label: "Play", app: "Chrome", bundleID: "com.google.Chrome")), .allow),
            ("resend is not send", click(Spot(label: "Sender", app: "Mail", bundleID: "com.apple.mail")), .allow),
            ("Send by name, unlabelled", click(Spot(label: nil, app: "Mail", bundleID: "com.apple.mail"), byName: "send"),
             .confirm("Click “send” in Mail", .send)),
            ("Delete under another name", click(Spot(label: "Delete", app: "Mail", bundleID: "com.apple.mail"),
                                                byName: "bin"), .confirm("Click “Delete” in Mail", .remove)),
            ("Reply by name", click(Spot(label: "Reply", app: "Mail", bundleID: "com.apple.mail"), byName: "reply"),
             .allow),
            ("Merge, unseen", pressUnseen(Spot(label: "Merge pull request", app: "Chrome", bundleID: "com.google.Chrome"),
                                          isButton: true), .confirm("Press “Merge pull request” in Chrome", .pay)),
            ("a long button, unseen", pressUnseen(Spot(label: "Yes, send it to all of the guests", app: "Calendar",
                                                       bundleID: "com.apple.iCal"), isButton: true),
             .confirm("Press “Yes, send it to all of the guests” in Calendar", .send)),
            ("a long link, unseen", pressUnseen(Spot(label: "Please confirm your booking for Friday", app: "Chrome",
                                                     bundleID: "com.google.Chrome"), isButton: false), .allow),
            ("Next, unseen", pressUnseen(Spot(label: "Next", app: "Chrome", bundleID: "com.google.Chrome"),
                                         isButton: true), .allow),
            ("Cancel, unseen", pressUnseen(Spot(label: "Cancel", app: "Chrome", bundleID: "com.google.Chrome"),
                                           isButton: true), .allow),
            ("Cancel plan, unseen", pressUnseen(Spot(label: "Cancel plan", app: "Chrome", bundleID: "com.google.Chrome"),
                                                isButton: true), .confirm("Press “Cancel plan” in Chrome", .pay)),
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
             .confirm("Press Return in Messages, which may send a message", .send)),
            ("return in Chrome", key("return", modifiers: [], app: "Chrome", bundleID: "com.google.Chrome"), .allow),
            ("command+l", key("l", modifiers: ["command"], app: "Chrome", bundleID: "com.google.Chrome"), .allow),
            ("quit", key("q", modifiers: ["command"], app: "Pages", bundleID: "com.apple.iWork.Pages"),
             .allow),
            ("to the Bin", key("delete", modifiers: ["command"], app: "Finder", bundleID: "com.apple.finder"),
             .allow),
            ("empty the Bin", key("delete", modifiers: ["command", "shift"], app: "Finder", bundleID: "com.apple.finder"),
             .confirm("Empty the Bin in Finder", .remove)),
            ("empty the Bin at once", key("delete", modifiers: ["command", "option", "shift"], app: "Finder",
                                          bundleID: "com.apple.finder"), .confirm("Empty the Bin in Finder", .remove)),
            ("delete for good", key("delete", modifiers: ["command", "option"], app: "Finder", bundleID: "com.apple.finder"),
             .confirm("Delete the selected files for good in Finder", .remove)),
            ("send in Mail", key("d", modifiers: ["command", "shift"], app: "Mail", bundleID: "com.apple.mail"),
             .confirm("Send the message in Mail", .send)),
            ("the Desktop in Finder", key("d", modifiers: ["command", "shift"], app: "Finder", bundleID: "com.apple.finder"),
             .allow),
            ("delete a character", key("delete", modifiers: [], app: "Finder", bundleID: "com.apple.finder"), .allow),
            ("command+delete in a text editor", key("delete", modifiers: ["command"], app: "TextEdit",
                                                    bundleID: "com.apple.TextEdit"), .allow),
            ("quitting an app", quit("com.apple.Preview"), .allow),
            ("quitting a password manager", quit("com.apple.Passwords"),
             .refuse("Groot doesn't control password managers.")),
            ("quitting Groot", quit("local.groot.helper"), .refuse("Groot doesn't control System Settings or itself.")),
            ("quitting Finder", quit("com.apple.finder"),
             .refuse("Finder is always running: close its windows instead.")),
            ("stroke on a canvas", drag(from: canvas, to: canvas), .allow),
            ("file onto Trash", drag(from: Spot(label: "Notes.txt", app: "Finder", bundleID: "com.apple.finder"),
                                     to: Spot(label: "Trash", app: "Dock", bundleID: "com.apple.dock")),
             .confirm("Drag onto “Trash” in Dock", .remove)),
            ("from a Delete button", drag(from: Spot(label: "Delete", app: "Chrome", bundleID: "com.google.Chrome"),
                                          to: canvas), .confirm("Drag from “Delete” in Chrome", .remove)),
            ("into a terminal", drag(from: canvas, to: Spot(label: nil, app: "Terminal", bundleID: "com.apple.Terminal")),
             .refuse("Groot doesn't control terminals.")),
        ]
        let labels: [(String, Commit?)] = [
            ("Send", .send), ("Submit", .send), ("Submit payment", .pay), ("Submit order", .pay), ("Pay and send", .pay), ("Confirm", .pay),
            ("Delete", .remove), ("Log out", .system), ("Reply", nil),
        ]
        let cards: [(String, Commit?)] = [
            ("Send the message 'Delete the old one' to Ariel in Slack", .send),
            ("Send Ariel's note about the book", .send),
            ("Submit the form in Chrome", .send),
            ("Submit the order on Amazon", .pay),
            ("Delete “Send later” from the list", .remove),
            ("Buy the ticket and send it to Ariel", .pay),
            ("Rename the file to Q3 budget", nil),
            ("Reply to Ariel with 'On my way'", .send),
            ("Message Ariel that the deck is ready", .send),
            ("Place the order on Amazon", .pay),
            ("Send the payment to Ariel", .pay),
            ("Send Ariel the order number", .send),
            ("Submit the order form", .send),
            ("Complete the purchase", .pay),
            ("Click “Send” in Mail", .send),
            ("Click “Buy now” in Safari", .pay),
            ("Press Return to send the message", .send),
            ("Press Return in Slack, which may send a message", .send),
            ("Press Return to search", nil),
            ("Empty the Bin in Finder", .remove),
            ("Shut down the Mac", .system),
            ("ask Ariel to send the deck", nil),
            // Harmless steps that name what another step would commit to.
            ("Go to checkout on Amazon", nil),
            ("Add the book to the cart", nil),
            ("Confirm the cookie settings", nil),
            ("Save the post as a draft", nil),
            ("Open the page to buy tickets", nil),
        ]
        let kinds = labels.map { ("label", $0.0, Commit(label: $0.0), $0.1) } + cards.map { ("card", $0.0, Commit(card: $0.0), $0.1) }
        var passed = true
        for (what, text, got, expected) in kinds {
            passed = passed && got == expected
            print("\(got == expected ? "ok  " : "FAIL") control: \(what) “\(text)” commits to: \(String(describing: got))")
        }
        for (name, got, expected) in cases {
            let ok = got == expected
            passed = passed && ok
            print("\(ok ? "ok  " : "FAIL") control: \(name): \(got)")
        }
        return passed
    }
}
