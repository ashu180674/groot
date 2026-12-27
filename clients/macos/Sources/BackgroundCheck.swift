// `Groot --check-background <port>`: does the steps of a background task on real
// windows, and fails if the user's app or desktop changed at any moment.
//
// Run by clients/macos/check-background.sh, which serves the pages. It works in a
// browser made from Chrome that isn't running, with a profile of its own, and needs
// Accessibility for the terminal it is started from. Starting the browser takes the
// front for a few seconds; what is checked begins once the user's app has it back.

import AppKit

@MainActor
enum BackgroundCheck {
    private static let browsers = ["com.microsoft.edgemac", "com.brave.Browser", "com.google.Chrome"]
    private static var moved: [String] = []
    private static var failed = false

    static func run(port: Int) async -> Bool {
        let workspace = NSWorkspace.shared
        guard Permissions.accessibility else { return say("needs Accessibility for this terminal", false) }
        guard let user = workspace.frontmostApplication,
            let id = browsers.first(where: {
                workspace.urlForApplication(withBundleIdentifier: $0) != nil
                    && NSRunningApplication.runningApplications(withBundleIdentifier: $0).isEmpty
            }), let url = workspace.urlForApplication(withBundleIdentifier: id)
        else { return say("needs Edge, Brave or Chrome installed and not running", false) }
        let name = url.deletingPathExtension().lastPathComponent
        let task = BackgroundController(panel: Panel(model: PanelModel(seedling: SeedlingModel()))) { true }
        task.begin("check")
        defer { task.end("check") }

        // While it is closed: refused, since it would come forward.
        watch()
        await step(task, "a closed browser isn't started", ["action": "open_app", "name": name], fails: "Tell them to open")
        let address = "http://127.0.0.1:\(port)"
        await step(task, "nor for a page", ["action": "open_url", "url": address, "app": name], fails: "Tell them to open")
        let before = moved

        let profile = FileManager.default.temporaryDirectory.appendingPathComponent("groot-check-\(UUID().uuidString)")
        let browser = Process()
        browser.executableURL = Bundle(url: url)?.executableURL
        browser.arguments = ["--user-data-dir=\(profile.path)", "--no-first-run", "--no-default-browser-check", "about:blank"]
        browser.standardError = FileHandle.nullDevice
        browser.standardOutput = FileHandle.nullDevice
        do { try browser.run() } catch { return say("\(name) didn't start", false) }
        try? await Task.sleep(for: .seconds(5))
        bringBack(user)
        try? await Task.sleep(for: .seconds(1.5))
        moved = before

        await step(task, "a page in a new tab", ["app": name, "action": "open_url", "url": "\(address)/index.html"], says: "Who is watching?")
        await step(task, "a profile on it", ["app": name, "action": "press", "element": "Ashutosh"], says: "Watching as Ashutosh")
        await step(task, "a field", ["app": name, "action": "fill", "field": "Search", "text": "Overlord"], says: "Results for Overlord")
        await step(task, "two buttons by one name", ["app": name, "action": "press", "element": "Details"], fails: "Say which, from 1 to 2")
        await step(task, "the second of them", ["app": name, "action": "press", "element": "Details", "which": 2], says: "Details of 2")
        await step(task, "a link to another site", ["app": name, "action": "press", "element": "Fan site"], says: "Another site")
        await step(task, "closing its tab", ["app": name, "action": "close_tab", "tab": "Another site"], says: "Closed the tab")
        await step(task, "an episode", ["app": name, "action": "press", "element": "E1 The dawn"], says: "Now playing")
        await step(task, "pausing it", ["app": name, "action": "press", "element": "Pause"], says: "Paused")
        await step(task, "a blank tab", ["app": name, "action": "press", "element": "New Tab"], fails: "Open the page itself")

        _ = say("the user's app and desktop never changed" + (moved.isEmpty ? "" : ": " + moved.joined(separator: ", ")), moved.isEmpty)
        browser.terminate()
        browser.waitUntilExit()
        try? FileManager.default.removeItem(at: profile)
        bringBack(user)
        return !failed
    }

    private static func watch() {
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            MainActor.assumeIsolated { moved.append("\(app?.localizedName ?? "an app") came forward") }
        }
        center.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { moved.append("the desktop changed") }
        }
    }

    private static func step(
        _ task: BackgroundController, _ what: String, _ command: JSON, says: String? = nil, fails: String? = nil
    ) async {
        let reply = await task.handle(command)
        let text = ["note", "window", "error"].compactMap { reply[$0] as? String }.joined(separator: "\n")
        let ok = (reply["ok"] as? Bool) == (fails == nil) && text.contains(says ?? fails ?? "")
        _ = say(what, ok)
        if !ok { print("     got: \(Controller.clip(text.replacingOccurrences(of: "\n", with: " | "), 600))") }
        // An app comes forward a little after it was asked to.
        try? await Task.sleep(for: .milliseconds(500))
    }

    private static func say(_ what: String, _ ok: Bool) -> Bool {
        print("\(ok ? "ok  " : "FAIL") background: \(what)")
        failed = failed || !ok
        return ok
    }

    private static func bringBack(_ app: NSRunningApplication) {
        AXUIElementSetAttributeValue(
            AXUIElementCreateApplication(app.processIdentifier), kAXFrontmostAttribute as CFString, kCFBooleanTrue)
    }
}
