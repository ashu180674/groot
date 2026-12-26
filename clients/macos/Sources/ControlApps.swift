// Finding an installed app by the name the user would say: what Spotlight is
// for, without Spotlight. Groot's keys go to one app, never to macOS, so ⌘Space
// opens nothing; `open_app` looks in the same index instead.

import AppKit

/// Which of the apps' names a spoken one means.
enum AppNames {
    enum Match: Equatable {
        case one(String)
        case several([String])
        case none(similar: [String])
    }

    /// The whole name, else the only one with those words in it, else the only
    /// one with those letters. Never a guess between two.
    static func match(_ said: String, among names: [String]) -> Match {
        let wanted = plain(said)
        guard !wanted.isEmpty else { return .none(similar: []) }
        let unique = Array(Set(names)).sorted()
        let squeezed = wanted.replacingOccurrences(of: " ", with: "")
        let tiers: [(String) -> Bool] = [
            { $0 == wanted },
            { $0.replacingOccurrences(of: " ", with: "") == squeezed },
            { " \($0) ".contains(" \(wanted) ") },
            { $0.contains(wanted) },
        ]
        for fits in tiers {
            let found = unique.filter { fits(plain($0)) }
            if found.count == 1 { return .one(found[0]) }
            if !found.isEmpty { return .several(found) }
        }
        return .none(similar: Array(unique.filter { alike(wanted, plain($0)) }.prefix(5)))
    }

    /// Misheard names mostly start right: "Token Wagon" for TokenBar.
    private static func alike(_ said: String, _ name: String) -> Bool {
        said.split(separator: " ").contains { word in
            word.count >= 4 && name.split(separator: " ").contains { $0.hasPrefix(word.prefix(4)) }
        }
    }

    private static func plain(_ name: String) -> String {
        name.lowercased().replacingOccurrences(of: ".app", with: "").trimmingCharacters(in: .whitespaces)
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let names = ["Claude", "Google Chrome", "Microsoft Word", "Notes", "Passwords", "TokenBar", "Xcode", "Mail"]
        let cases: [(String, Match, Match)] = [
            ("the whole name", match("notes", among: names), .one("Notes")),
            ("one of its words", match("Chrome", among: names), .one("Google Chrome")),
            ("a word before letters inside another", match("word", among: names), .one("Microsoft Word")),
            ("said as two words", match("token bar", among: names), .one("TokenBar")),
            ("said with .app", match("Mail.app", among: names), .one("Mail")),
            ("the whole name before longer ones", match("Claude", among: names + ["Claude Helper"]), .one("Claude")),
            ("two that fit", match("chrome", among: names + ["Chrome Beta"]), .several(["Chrome Beta", "Google Chrome"])),
            ("misheard", match("Token Wagon", among: names), .none(similar: ["TokenBar"])),
            ("not there", match("Figma", among: names), .none(similar: [])),
            ("nothing", match(" ", among: names), .none(similar: [])),
        ]
        for (name, got, expected) in cases { print("\(got == expected ? "ok  " : "FAIL") apps: \(name): \(got)") }
        return cases.allSatisfy { $0.1 == $0.2 }
    }
}

@MainActor
enum Apps {
    private static let folders = [
        "/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
        NSHomeDirectory() + "/Applications",
    ]
    /// Where the index is searched too, folders inside included. Never all of
    /// the disk: an app in Downloads was not installed.
    private static let indexed = [
        "/Applications", "/System/Applications", "/System/Library/CoreServices/Applications",
        NSHomeDirectory() + "/Applications",
    ]

    /// The app called `name`, unless it is off limits.
    static func find(_ name: String) throws -> URL {
        let url = try locate(name)
        if case .refuse(let reason) = ControlRules.app(Bundle(url: url)?.bundleIdentifier ?? "") {
            throw HelperError(reason)
        }
        return url
    }

    private static func locate(_ name: String) throws -> URL {
        let wanted = name.lowercased().trimmingCharacters(in: .whitespaces)
        let running = NSWorkspace.shared.runningApplications.first {
            $0.localizedName?.lowercased() == wanted && $0.activationPolicy != .prohibited
        }
        if let url = running?.bundleURL { return url }
        let listed = folders.flatMap { folder in
            ((try? FileManager.default.contentsOfDirectory(atPath: folder)) ?? [])
                .filter { $0.hasSuffix(".app") }
                .map { URL(fileURLWithPath: folder).appendingPathComponent($0) }
        }
        if case .one(let found) = AppNames.match(name, among: listed.map(called)),
            let url = listed.first(where: { called($0) == found }), called(url).lowercased() == wanted || !isHidden(url)
        {
            return url
        }
        // Not plainly one of those: every installed app, less those with nothing to show.
        let all = Dictionary((listed + inIndex()).map { (called($0), $0) }, uniquingKeysWith: { first, _ in first })
            .filter { $0.key.lowercased() == wanted || !isHidden($0.value) }
        switch AppNames.match(name, among: Array(all.keys)) {
        case .one(let found):
            guard let url = all[found] else { throw HelperError("There is no app called “\(name)” on this Mac.") }
            return url
        case .several(let names):
            throw HelperError("Several apps match “\(name)”: \(names.prefix(8).joined(separator: ", ")). Nothing was opened.")
        case .none(let similar):
            let close = similar.isEmpty ? "" : " Similar names: \(similar.joined(separator: ", "))."
            throw HelperError("There is no app called “\(name)” on this Mac.\(close)")
        }
    }

    /// The running app called `name` (or whose name contains it), unless it is off limits.
    static func running(_ name: String) throws -> NSRunningApplication {
        let wanted = name.lowercased().trimmingCharacters(in: .whitespaces)
        let running = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        guard
            let app = running.first(where: { $0.localizedName?.lowercased() == wanted })
                ?? running.first(where: { $0.localizedName?.lowercased().contains(wanted) == true })
        else { throw HelperError("\(name) isn't running. Open it with open_app.") }
        if case .refuse(let reason) = ControlRules.app(app.bundleIdentifier ?? "") { throw HelperError(reason) }
        return app
    }

    /// The app that opens `address`: the one asked for, or the user's browser.
    static func browser(for address: String, named name: String?) throws -> (url: URL, browser: URL) {
        guard let url = URL(string: address), ["http", "https"].contains(url.scheme?.lowercased() ?? "") else {
            throw HelperError("Groot opens only http and https addresses.")
        }
        if let name, !name.trimmingCharacters(in: .whitespaces).isEmpty { return (url, try find(name)) }
        guard let browser = NSWorkspace.shared.urlForApplication(toOpen: url) else {
            throw HelperError("No browser would open that address.")
        }
        if case .refuse(let reason) = ControlRules.app(Bundle(url: browser)?.bundleIdentifier ?? "") {
            throw HelperError(reason)
        }
        return (url, browser)
    }

    private static func called(_ url: URL) -> String { url.deletingPathExtension().lastPathComponent }

    /// With nothing to show, such as another app's link handler: opened only by its whole name.
    private static func isHidden(_ url: URL) -> Bool {
        let background = Bundle(url: url)?.object(forInfoDictionaryKey: "LSBackgroundOnly")
        return (background as? NSNumber)?.boolValue ?? ["1", "YES", "true"].contains(background as? String ?? "")
    }

    /// Installed apps from the index Spotlight searches, not those inside another app.
    private static func inIndex() -> [URL] {
        guard
            let query = MDQueryCreate(
                nil, "kMDItemContentType == 'com.apple.application-bundle'" as CFString, nil, nil)
        else { return [] }
        MDQuerySetSearchScope(query, indexed as CFArray, 0)
        guard MDQueryExecute(query, CFOptionFlags(kMDQuerySynchronous.rawValue)) else { return [] }
        return (0..<MDQueryGetResultCount(query)).compactMap { index in
            let item = unsafeBitCast(MDQueryGetResultAtIndex(query, index), to: MDItem.self)
            guard let path = MDItemCopyAttribute(item, kMDItemPath) as? String, !path.contains(".app/") else { return nil }
            return URL(fileURLWithPath: path)
        }
    }
}
