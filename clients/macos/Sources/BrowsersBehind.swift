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
// be. A tab added with an Apple event doesn't, which macOS lets the user allow
// for each browser, once.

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

/// A new tab in a browser's front window, wherever that is.
enum BrowserTab {
    /// Whether the browser takes scripts, as those made from Chrome do.
    @MainActor static func isOffered(by app: NSRunningApplication) -> Bool {
        let info = app.bundleURL.flatMap(Bundle.init(url:))?.infoDictionary
        return Elements.isChromium(app.processIdentifier) && info?["OSAScriptingDefinition"] != nil
    }

    /// Opens `url` there. False when the browser can't, or the user hasn't allowed it.
    @MainActor static func open(_ url: URL, in app: NSRunningApplication) async -> Bool {
        guard isOffered(by: app), let bundleID = app.bundleIdentifier, await isAllowed(bundleID),
            let script = NSAppleScript(source: source(url, bundleID))
        else { return false }
        var problem: NSDictionary?
        script.executeAndReturnError(&problem)
        // The error's number only: its text may hold the address.
        if let problem { HelperLog.warning("a browser took no tab (\(problem[NSAppleScript.errorNumber] ?? "?"))") }
        return problem == nil
    }

    /// Asks the user the first time, in macOS' own words. Waits for the answer,
    /// so never on the main thread.
    private static func isAllowed(_ bundleID: String) async -> Bool {
        await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let target = NSAppleEventDescriptor(bundleIdentifier: bundleID)
                let status = AEDeterminePermissionToAutomateTarget(target.aeDesc, typeWildCard, typeWildCard, true)
                continuation.resume(returning: status == noErr)
            }
        }
    }

    private static func source(_ url: URL, _ bundleID: String) -> String {
        """
        tell application id \(quoted(bundleID))
            with timeout of 3 seconds
                make new tab at end of tabs of window 1 with properties {URL:\(quoted(url.absoluteString))}
            end timeout
        end tell
        """
    }

    /// As an AppleScript text: nothing in an address can end it and be run.
    private static func quoted(_ text: String) -> String {
        "\"" + text.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let checks = [
            ("an address as text", quoted("https://example.com/?q=a") == #""https://example.com/?q=a""#),
            ("one that tries to end it", quoted(#"a" & (do shell script "x") & "\"#)
                == #""a\" & (do shell script \"x\") & \"\\""#),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") tab: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
