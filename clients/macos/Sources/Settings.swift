// The CLI owns choices, validation, defaults and the .env file.
// Secret values travel only on stdin and are never read back.
//
// One page per group: a header, then its settings as rows on one card, the
// control at the end of each row. A switch or a menu applies at once; a field
// applies on Return (or its check button), and Esc puts it back.
import SwiftUI

private struct Catalog: Decodable {
    let service_here: Bool
    /// Whether the ChatGPT plan is signed in to, for the Model page.
    let chatgpt_signed_in: Bool
    let quiet_hours: QuietPreview
    let settings: [Setting]
}

/// What still arrives during quiet hours, worked out by the CLI.
private struct QuietPreview: Decodable {
    struct Notice: Decodable, Identifiable {
        let name, fate, detail: String
        var id: String { name }
    }

    let summary: String
    let notices: [Notice]
}

/// How one channel's test went.
private struct ChannelTest: Decodable {
    let channel: String
    let ok: Bool
    let message: String
}

private struct Setting: Identifiable, Decodable {
    let name, group, help, scope, kind: String
    /// Optional subsection heading within a settings page.
    let section: String?
    /// Optional visibility conditions: visible when any listed setting matches.
    let when: [String: [String]]?
    /// The model provider this setting is for; shown only while it is chosen.
    let provider: String?
    /// Optional status line under the help text (e.g. download state/size).
    let note: String?
    let value: JSONValue
    let choices: [String]
    /// Optional display labels for choices; raw values remain in .env.
    let labels: [String: String]?
    /// Values worth offering for free text; any other value still goes.
    let suggestions: [String]
    /// The numbers it takes, values to copy, and what a change restarts.
    let range: String
    let examples: [String]
    let restarts: String
    let in_env_file, from_environment: Bool
    let `default`: JSONValue?

    var id: String { name }
    var initial: String { kind == "secret" ? "" : value.text }
    var typed: Bool { !["bool", "choice", "multiselect"].contains(kind) }
    var resettable: Bool { in_env_file && `default` != nil }

    /// One line under the help: "5 to 300 · Default 20 · Restarts voice".
    var hint: String {
        let usual = kind == "secret" || !typed ? "" : `default`?.text ?? ""
        return [
            range.isEmpty ? "" : "Takes \(range)",
            examples.isEmpty ? "" : "For example \(examples.joined(separator: " or "))",
            usual.isEmpty ? "" : "Default \(usual)",
            restarts,
        ].filter { !$0.isEmpty }.joined(separator: "  ·  ")
    }

    func label(for choice: String) -> String {
        labels?[choice] ?? choice
    }

    func visible(in catalog: Catalog, provider chosen: String?) -> Bool {
        if let provider, provider != chosen { return false }
        guard let when, !when.isEmpty else { return true }
        return when.contains { key, allowed in
            guard let actual = catalog.settings.first(where: { $0.name == key })?.value.text else {
                return false
            }
            return allowed.contains(actual)
        }
    }

    /// `voice_tts_voice` in Voice is "Text to speech voice": the group's own
    /// name is dropped, and the short forms are spelled out.
    var title: String {
        if let given = Self.titles[name] { return given }
        var words = name.split(separator: "_").map(String.init)
        if words.count > 1, words.first == group.lowercased(), words.dropFirst() != ["enabled"] {
            words.removeFirst()
        }
        let text = words.map { Self.spelled[$0] ?? $0 }.joined(separator: " ")
        return text.prefix(1).uppercased() + text.dropFirst()
    }

    /// Settings whose own name says too little.
    private static let titles = [
        "notify_channel": "Notification channels",
        "journal_days": "Days past conversations are kept",
        "trace_enabled": "Keep the timeline",
        "trace_retention_days": "Days the timeline is kept",
        "retention_days": "Days mail records are kept",
        "task_retention_days": "Days finished tasks are kept",
    ]

    /// Whether every word typed in the search field is somewhere in this setting.
    func matches(_ words: [String]) -> Bool {
        Self.matches(words, in: [title, name, help, group, section ?? ""] + choices.map(label(for:)))
    }

    static func matches(_ words: [String], in texts: [String]) -> Bool {
        let text = texts.joined(separator: " ").replacingOccurrences(of: "_", with: " ").lowercased()
        return words.allSatisfy(text.contains)
    }

    private static let spelled = [
        "llm": "LLM", "api": "API", "url": "URL", "id": "ID", "ttl": "TTL",
        "openai": "OpenAI", "chatgpt": "ChatGPT", "compat": "compatible", "dir": "folder",
        "stt": "speech to text", "tts": "text to speech",
    ]
}

/// How a group appears: its place in the sidebar, its symbol and one line about
/// it. A group the catalog adds later still shows, after these, plainly.
private struct Section: Identifiable {
    let title, symbol, about: String
    var id: String { title }

    static let toolWriting = "Made by Groot"

    static let known = [
        Section(title: "General", symbol: "gearshape", about: "How Groot looks, your time zone, and when a question follows up."),
        Section(title: "Model", symbol: "sparkles", about: "Which model answers, and how hard it works."),
        Section(title: toolWriting, symbol: "wand.and.stars", about: "Which model writes the small tools Groot makes for you."),
        Section(title: "Google", symbol: "calendar", about: "The assistant's Google account: calendars and mail."),
        Section(title: "Holds", symbol: "calendar.badge.clock", about: "Time Groot proposes to keep free on your calendar."),
        Section(title: "Schedule", symbol: "clock", about: "When briefings and mail alerts happen."),
        Section(title: "Notifications", symbol: "bell", about: "Where briefings, alerts and reminders reach you."),
        Section(title: ChatApp.page, symbol: "bubble.left.and.bubble.right", about: "Talk to Groot from an app on your phone, and get every notification there."),
        Section(title: "Voice", symbol: "waveform", about: "How Groot listens and speaks."),
        Section(title: MCPPane.title, symbol: "puzzlepiece.extension", about: MCPPane.about),
        Section(title: PrivacyPane.title, symbol: "hand.raised", about: PrivacyPane.about),
        Section(title: "Advanced", symbol: "slider.horizontal.3", about: "Connections, limits and folders. Most people never change these."),
    ]

    static func all(in catalog: Catalog) -> [Section] {
        let groups = catalog.settings.map(\.group).reduce(into: [MCPPane.title]) { seen, group in
            if !seen.contains(group) { seen.append(group) }
        }
        let titles = known.map(\.title)
        return known.filter { groups.contains($0.title) }
            + groups.filter { !titles.contains($0) }.map { Section(title: $0, symbol: "circle.grid.2x2", about: "") }
    }
}

@MainActor
private final class Preferences: ObservableObject {
    @Published var catalog: Catalog?
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false
    /// A speech model downloading after a voice change: how much is done (0–1),
    /// or nil when nothing is downloading or its size is not known yet.
    @Published var progress: Double?
    @Published var revision = 0
    /// Suggestions that take asking (the models a provider lists, this Mac's
    /// voices and devices), by setting; they arrive after the catalog.
    @Published var asked: [String: [String]] = [:]
    /// The browser sign-in to ChatGPT under way, so it can be cancelled.
    @Published var signingIn: Process?
    /// Each channel's last test since the window opened or its settings changed.
    @Published var channelTests: [String: ChannelTest] = [:]
    private var voiceSuggestionsGeneration = 0
    let apply: (String, String) async -> Void

    init(apply: @escaping (String, String) async -> Void) { self.apply = apply }

    func reload() async {
        let output = await Groot.run(["settings", "--json"])
        guard output.status == 0,
              let result = try? JSONDecoder().decode(Catalog.self, from: Data(output.stdout.utf8))
        else {
            failed = true
            message = "Unable to load settings. \(output.error)"
            return
        }
        catalog = result
        revision += 1
    }

    func askSuggestions() async {
        let generation = voiceSuggestionsGeneration
        let output = await Groot.run(["settings", "suggest"])
        guard output.status == 0,
              var found = try? JSONDecoder().decode([String: [String]].self, from: Data(output.stdout.utf8))
        else { return }
        if generation != voiceSuggestionsGeneration {
            found["voice_tts_voice"] = asked["voice_tts_voice"]
        }
        asked = found
    }

    /// What to offer for a setting: live results when available, otherwise its
    /// built-in suggestions (never stale voice lists from a previous engine).
    func suggestions(for entry: Setting) -> [String] {
        if entry.name == "voice_tts_voice" {
            let voices = entry.suggestions.isEmpty ? (asked[entry.name] ?? []) : entry.suggestions
            return voices.reduce(into: [String]()) { kept, value in
                if !value.isEmpty && !kept.contains(value) { kept.append(value) }
            }
        }
        let offered = (asked[entry.name] ?? []) + entry.suggestions
        guard !offered.isEmpty else { return [] }
        return (offered + [entry.value.text]).reduce(into: [String]()) { kept, value in
            if !value.isEmpty && !kept.contains(value) { kept.append(value) }
        }
    }

    /// ChatGPT's own sign-in, in the browser, as `groot chatgpt-login`.
    func signInWithChatGPT() {
        failed = false
        message = "Finish signing in to ChatGPT in your browser…"
        Task {
            let output = await Groot.run(["chatgpt-login"], started: { [weak self] in self?.signingIn = $0 })
            let cancelled = signingIn == nil
            signingIn = nil
            if cancelled { return }
            await accountChanged(output, done: "Signed in with ChatGPT.", failure: "ChatGPT sign-in failed.")
        }
    }

    func cancelSignIn() {
        let process = signingIn
        signingIn = nil
        process?.terminate()
        message = "Sign-in cancelled."
    }

    func signOutOfChatGPT() {
        failed = false
        message = "Signing out of ChatGPT…"
        Task {
            let output = await Groot.run(["chatgpt-logout"])
            await accountChanged(output, done: "Signed out of ChatGPT.", failure: "Couldn't sign out.")
        }
    }

    private func accountChanged(_ output: Groot.Output, done: String, failure: String) async {
        guard output.status == 0 else {
            failed = true
            message = "\(failure) \(output.error)"
            return
        }
        await apply("service", "chatgpt_sign_in")
        await reload()
        message = done
    }

    /// Sends a test message to one channel, or to each selected one, as `groot notify-test`.
    func testNotifications(_ channel: String? = nil) {
        busy = true
        failed = false
        message = "Sending a test message…"
        Task {
            defer { busy = false }
            let output = await Groot.run(["notify-test"] + (channel.map { [$0] } ?? []) + ["--json"])
            guard output.status == 0,
                let results = try? JSONDecoder().decode([ChannelTest].self, from: Data(output.stdout.utf8))
            else {
                failed = true
                message = output.error
                return
            }
            for result in results { channelTests[result.channel] = result }
            let broken = results.filter { !$0.ok }.count
            failed = broken > 0
            message = broken == 0 ? "Test sent." : "\(broken) of \(results.count) failed: see above."
        }
    }

    /// Saves one setting (nil restores its default); false if the CLI refused it.
    @discardableResult
    func save(_ entry: Setting, _ value: String?) async -> Bool {
        busy = true
        failed = false
        progress = nil
        message = "Saving \(entry.title)…"
        defer { busy = false }
        let output = await Groot.run(
            ["settings", value == nil ? "unset" : "set", entry.name], input: value)
        guard output.status == 0 else {
            failed = true
            message = output.error
            return false
        }
        // Switching TTS clears the cached voice list and resets any voice name
        // belonging to the previous engine so the new engine starts cleanly.
        if entry.name == "voice_tts" {
            voiceSuggestionsGeneration += 1
            asked.removeValue(forKey: "voice_tts_voice")
            if let voiceSetting = catalog?.settings.first(where: { $0.name == "voice_tts_voice" }),
               voiceSetting.in_env_file && !voiceSetting.from_environment {
                _ = await Groot.run(["settings", "unset", "voice_tts_voice"])
            }
        }
        message = "\(entry.title) saved."
        // An earlier result says nothing about the new destination.
        if ["Notifications", ChatApp.page].contains(entry.group) { channelTests = [:] }
        await apply(entry.scope, entry.name)
        await reload()
        if entry.name == "voice_tts" {
            Task { await askSuggestions() }
        }
        return true
    }
}

private struct SettingRow: View {
    let entry: Setting
    @ObservedObject var preferences: Preferences
    @State private var draft: String

    init(entry: Setting, preferences: Preferences) {
        self.entry = entry
        self.preferences = preferences
        _draft = State(initialValue: entry.initial)
    }

    private var edited: Bool { entry.typed && draft != entry.initial }
    private var offered: [String] { preferences.suggestions(for: entry) }

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(entry.title).font(Typeface.body)
                    if entry.from_environment { Tag("Set in the environment") }
                }
                Text(entry.help)
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text(entry.hint)
                    .font(Typeface.key)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let note = entry.note, !note.isEmpty {
                    Tag(note)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            control.disabled(entry.from_environment)
            // A fixed slot, so every control ends on the same line.
            ZStack { trailing }.frame(width: 22, height: 22)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }

    @ViewBuilder
    private var control: some View {
        switch entry.kind {
        case "bool":
            Toggle(entry.title, isOn: Binding(get: { draft == "true" }, set: { choose(String($0)) }))
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.small)
        case "multiselect":
            VStack(alignment: .leading, spacing: 7) {
                ForEach(entry.choices, id: \.self) { choice in
                    Toggle(entry.label(for: choice), isOn: selection(for: choice))
                        .toggleStyle(.checkbox)
                }
            }
            .frame(width: 220, alignment: .leading)
        case "choice":
            Picker(entry.title, selection: Binding(get: { draft }, set: choose)) {
                ForEach(entry.choices, id: \.self) { choice in
                    Text(entry.label(for: choice)).tag(choice)
                }
            }
            .labelsHidden()
            .fixedSize()
        case "secret":
            SecureField(entry.value.text == "true" ? "Saved · type to replace" : "Not set", text: $draft)
                .grootField()
                .frame(width: 220)
                .onSubmit(commit)
                .onExitCommand { draft = entry.initial }
        case "int", "float":
            TextField(entry.default?.text ?? "", text: $draft)
                .multilineTextAlignment(.trailing)
                .grootField()
                .frame(width: TextSize.scaled(90))
                .onSubmit(commit)
                .onExitCommand { draft = entry.initial }
        default:
            TextField(entry.name == "voice_tts_voice" ? "Default for your language" : "Not set", text: $draft)
                .padding(.trailing, offered.isEmpty ? 0 : 16)
                .grootField()
                .overlay(alignment: .trailing) {
                    if !offered.isEmpty {
                        SuggestionMenu(
                            values: offered,
                            current: entry.value.text,
                            defaultLabel: entry.name == "voice_tts_voice" ? "Default for your language" : nil,
                            pick: { value in
                                if value.isEmpty {
                                    draft = ""
                                    Task { if await !preferences.save(entry, nil) { draft = entry.initial } }
                                } else {
                                    choose(value)
                                }
                            }
                        )
                    }
                }
                .frame(width: 240)
                .onSubmit(commit)
                .onExitCommand { draft = entry.initial }
        }
    }

    /// An edit waiting for Return, or else a way back to the default.
    @ViewBuilder
    private var trailing: some View {
        if edited {
            IconButton(symbol: "checkmark", help: "Save (Return). Esc puts it back.", filled: true, action: commit)
        } else if entry.resettable && !entry.from_environment {
            IconButton(
                symbol: "arrow.uturn.backward",
                help: entry.kind == "secret" ? "Clear the saved value" : "Restore \(entry.default?.text ?? "")"
            ) { Task { await preferences.save(entry, nil) } }
        }
    }

    private func selection(for choice: String) -> Binding<Bool> {
        Binding(
            get: { draft.split(separator: ",").contains(Substring(choice)) },
            set: { enabled in
                let current = Set(draft.split(separator: ",").map(String.init))
                let selected = entry.choices.filter { $0 == choice ? enabled : current.contains($0) }
                choose(selected.isEmpty ? (entry.default?.text ?? "") : selected.joined(separator: ","))
            })
    }

    /// A switch or a menu applies at once, and goes back if the CLI refuses it.
    private func choose(_ value: String) {
        draft = value
        Task { if await !preferences.save(entry, value) { draft = entry.initial } }
    }

    /// A field keeps what was typed when the CLI refuses it, to be corrected.
    private func commit() {
        if edited { Task { await preferences.save(entry, draft) } }
    }
}

/// Light, dark or as the Mac is. Kept on this Mac and applied at once: no restart.
private struct AppearanceRow: View {
    @AppStorage(Appearance.key) private var choice = Appearance.system

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Appearance").font(Typeface.body)
                Text("How Groot's panel, buddy and windows look. Kept on this Mac.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Picker("Appearance", selection: $choice) {
                ForEach(Appearance.allCases) { Text($0.title).tag($0) }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .fixedSize()
            // The same trailing slot as every setting row.
            Color.clear.frame(width: 22, height: 22)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .onChange(of: choice) { choice.apply() }
    }
}

/// How large Groot's text is. Kept on this Mac and applied at once: no restart.
private struct TextSizeRow: View {
    @AppStorage(TextSize.key) private var choice = TextSize.standard

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Text size").font(Typeface.body)
                Text("How large the text is in Groot's panel, buddy and windows. Kept on this Mac.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Picker("Text size", selection: $choice) {
                ForEach(TextSize.allCases) { Text($0.title).tag($0) }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .fixedSize()
            // The same trailing slot as every setting row.
            Color.clear.frame(width: 22, height: 22)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }
}

/// Whether Groot says its responses aloud. Kept on this Mac and applied at once,
/// even to what is being said.
private struct SpokenResponsesRow: View {
    @AppStorage(VoiceOutput.key) private var spoken = true

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Speak responses").font(Typeface.body)
                Text("Off, Groot shows its answers in larger text and says nothing. It still listens. "
                    + "Listening sounds and reminders have their own settings. Kept on this Mac.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Toggle("Speak responses", isOn: $spoken)
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.small)
            // The same trailing slot as every setting row.
            Color.clear.frame(width: 22, height: 22)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }
}

/// The settings kept on this Mac, at the top of their page and found by search too.
private enum LocalSetting: String, CaseIterable, Identifiable {
    case appearance, textSize, pointer, speech

    static let general: [LocalSetting] = [.appearance, .textSize, .pointer]
    /// On the Voice page, under Speaking.
    static let speaking: [LocalSetting] = [.speech]

    var id: String { rawValue }

    @ViewBuilder var row: some View {
        switch self {
        case .appearance: AppearanceRow()
        case .textSize: TextSizeRow()
        case .pointer: PointerRow()
        case .speech: SpokenResponsesRow()
        }
    }

    func matches(_ words: [String]) -> Bool {
        let text = switch self {
        case .appearance: "appearance light dark theme look general"
        case .textSize: "text size large larger font bigger accessibility general"
        case .pointer: "always show groot's pointer cursor general"
        case .speech: "speak responses spoken answers aloud voice output mute silent quiet speaking"
        }
        return Setting.matches(words, in: [text])
    }
}

/// Whether Groot's pointer shows while the buddy does, gliding to each target
/// before acting there. Kept on this Mac and applied at once.
private struct PointerRow: View {
    @AppStorage(ControlPointer.alwaysVisibleKey) private var alwaysVisible = false

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Always show Groot's pointer").font(Typeface.body)
                Text("Groot's pointer shows whenever the seedling is by your cursor, and moves in a straight "
                    + "line to each spot before Groot clicks, scrolls or types there. Kept on this Mac.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Toggle("Always show Groot's pointer", isOn: $alwaysVisible)
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.small)
            // The same trailing slot as every setting row.
            Color.clear.frame(width: 22, height: 22)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }
}

/// The arrows at the end of a field with suggestions: a menu of them, picked at once.
/// A long list of "Region/Place" names (time zones) is grouped by region.
private struct SuggestionMenu: View {
    let values: [String]
    let current: String
    var defaultLabel: String?
    let pick: (String) -> Void

    private var regions: [(region: String, values: [String])]? {
        guard values.count > 40, values.allSatisfy({ $0.contains("/") }) else { return nil }
        return values.reduce(into: []) { regions, value in
            let region = String(value.prefix { $0 != "/" })
            if regions.last?.region == region {
                regions[regions.count - 1].values.append(value)
            } else {
                regions.append((region, [value]))
            }
        }
    }

    var body: some View {
        Menu {
            if let defaultLabel {
                Button { pick("") } label: {
                    if current.isEmpty { Label(defaultLabel, systemImage: "checkmark") } else { Text(defaultLabel) }
                }
                Divider()
            }
            if let regions {
                ForEach(regions, id: \.region) { region in
                    Menu(region.region) {
                        ForEach(region.values, id: \.self) { value in
                            item(value, title: String(value.dropFirst(region.region.count + 1)))
                        }
                    }
                }
            } else {
                ForEach(values, id: \.self) { item($0, title: $0) }
            }
        } label: {
            Image(systemName: "chevron.up.chevron.down")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.secondary)
                .frame(width: 22, height: 22)
                .contentShape(Rectangle())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
        .padding(.trailing, 4)
        .help("Choose one, or type your own")
    }

    @ViewBuilder
    private func item(_ value: String, title: String) -> some View {
        Button { pick(value) } label: {
            if value == current { Label(title, systemImage: "checkmark") } else { Text(title) }
        }
    }
}

/// The sidebar: Groot's seedling, then one row per group.
private struct Sidebar: View {
    let sections: [Section]
    @Binding var selection: String
    @Binding var query: String
    @FocusState private var searching: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 8) {
                Seedling(state: .idle, t: 0)
                    .scaleEffect(26 / Seedling.size)
                    .frame(width: 26, height: 26)
                Text("Settings").font(Typeface.title)
            }
            .padding(.horizontal, 6)
            .padding(.bottom, 8)
            TextField("Search", text: $query)
                .grootField()
                .focused($searching)
                .onExitCommand { query = "" }
                .accessibilityLabel("Search settings")
                .padding(.bottom, 8)
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(sections) { section in
                        SidebarRow(section: section, selected: query.isEmpty && section.title == selection) {
                            query = ""
                            selection = section.title
                        }
                    }
                }
            }
            .scrollIndicators(.never)
        }
        // ⌘F, as in any window with a search field.
        .background(Button("Search") { searching = true }.keyboardShortcut("f").hidden())
        .padding(.top, 44)
        .padding(.horizontal, 10)
        .frame(width: TextSize.scaled(196))
        .frame(maxHeight: .infinity)
        .background(Palette.wash)
    }
}

private struct SidebarRow: View {
    let section: Section
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                Image(systemName: section.symbol)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(selected ? Palette.onAccent : Palette.accent)
                    .frame(width: 18)
                Text(section.title).font(Typeface.body)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .frame(height: TextSize.scaled(30))
            .foregroundStyle(selected ? Palette.onAccent : Color.primary)
            .background(
                RoundedRectangle(cornerRadius: Metrics.fieldRadius, style: .continuous)
                    .fill(selected ? Palette.accent : hovering ? Palette.wash : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

/// The top of a page: the group's symbol on a green tile, its name and what it holds.
private struct PaneHeader<Trailing: View>: View {
    let section: Section
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: section.symbol)
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Palette.onAccent)
                .frame(width: 34, height: 34)
                .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Palette.accent))
            VStack(alignment: .leading, spacing: 2) {
                Text(section.title).font(Typeface.field)
                if !section.about.isEmpty {
                    Text(section.about).font(Typeface.detail).foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 12)
            trailing
        }
    }
}

/// A chat app Groot can be talked to in. All of them are set up on one page.
private struct ChatApp {
    /// Its name for `groot notify-test`, and the setting that connects it.
    let channel, title, setting: String

    static let page = "Chat Apps"
    static let all = [ChatApp(channel: "discord", title: "Discord", setting: "discord_bot_token")]

    func isConnected(in catalog: Catalog) -> Bool {
        catalog.settings.first { $0.name == setting }?.value.text == "true"
    }
}

/// A test for each place notifications go to, with how its last one went.
private struct ChannelTests: View {
    let catalog: Catalog
    /// Leaves out the banners.
    var chatAppsOnly = false
    @ObservedObject var preferences: Preferences

    private var banners: Setting? { catalog.settings.first { $0.name == "notify_channel" } }

    /// The banners that are ticked, and the chat apps that are connected.
    private var selected: [String] {
        let apps = ChatApp.all.filter { $0.isConnected(in: catalog) }.map(\.channel)
        guard !chatAppsOnly, let banners else { return apps }
        let on = banners.value.text.split(separator: ",").map(String.init)
        return banners.choices.filter(on.contains) + apps
    }

    private func title(_ channel: String) -> String {
        ChatApp.all.first { $0.channel == channel }?.title ?? banners?.label(for: channel) ?? channel
    }

    var body: some View {
        if !selected.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                CardTitle(chatAppsOnly ? "Test the connection" : "Test each channel")
                Card {
                    ForEach(selected, id: \.self) { channel in
                        if channel != selected.first { Divider().padding(.leading, 14) }
                        row(channel, title: title(channel))
                    }
                }
                if !chatAppsOnly, selected.count > 1 {
                    HStack {
                        Spacer()
                        Button("Test All") { preferences.testNotifications() }
                            .buttonStyle(.secondary)
                            .disabled(preferences.busy)
                    }
                }
            }
        }
    }

    private func row(_ channel: String, title: String) -> some View {
        let result = preferences.channelTests[channel]
        return HStack(spacing: 14) {
            Image(systemName: result.map { $0.ok ? "checkmark.circle.fill" : "exclamationmark.circle.fill" } ?? "circle.dashed")
                .foregroundStyle(result.map { $0.ok ? Palette.accent : Palette.problem } ?? Color.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(Typeface.body)
                Text(result?.message ?? "Not tested since this window opened.")
                    .font(Typeface.detail)
                    .foregroundStyle(result?.ok == false ? Palette.problem : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    // What to do about it can hold an address to open.
                    .textSelection(.enabled)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Button("Test") { preferences.testNotifications(channel) }
                .buttonStyle(.secondary)
                .disabled(preferences.busy)
                .accessibilityLabel("Test \(title)")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }
}

/// What still arrives during quiet hours, and what waits.
private struct QuietHours: View {
    let preview: QuietPreview

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            CardTitle("During quiet hours")
            Card {
                Text(preview.summary)
                    .font(Typeface.body)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                ForEach(preview.notices) { notice in
                    Divider().padding(.leading, 14)
                    HStack(spacing: 14) {
                        Image(systemName: Self.symbols[notice.fate] ?? "bell")
                            .foregroundStyle(notice.fate == "arrives" ? Palette.accent : Color.secondary)
                            .frame(width: 18)
                            .accessibilityHidden(true)
                        Text(notice.name).font(Typeface.body)
                        Spacer(minLength: 12)
                        Text(notice.detail)
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.trailing)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 9)
                }
            }
        }
    }

    private static let symbols = [
        "arrives": "bell.fill", "held": "moon.fill", "outside": "sun.max", "off": "bell.slash",
    ]
}

/// The name over a card.
struct CardTitle: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(Typeface.detail.weight(.semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 4)
    }
}

/// What is happening, how it went, or what went wrong.
struct StatusLine: View {
    let busy: Bool
    let failed: Bool
    let message: String
    /// Said while there is nothing to report.
    var idle = ""
    var progress: Double?

    var body: some View {
        HStack(spacing: 8) {
            if let progress {
                ProgressView(value: progress).progressViewStyle(.linear).frame(width: 120)
            } else if busy {
                ProgressView().controlSize(.small)
            } else if failed {
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Palette.problem)
            } else if !message.isEmpty {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(Palette.accent)
            }
            Text(message.isEmpty ? idle : message)
                .font(Typeface.detail)
                .foregroundStyle(failed ? Palette.problem : Color.secondary)
                .lineLimit(2)
            Spacer(minLength: 0)
        }
    }
}

/// The line along the bottom of the window.
private struct StatusBar: View {
    let busy: Bool
    let failed: Bool
    let message: String
    var progress: Double?

    var body: some View {
        StatusLine(
            busy: busy, failed: failed, message: message, idle: "Changes restart the affected local services.",
            progress: progress
        )
        .padding(.horizontal, 20)
        .frame(minHeight: 38)
    }
}

private struct SettingsView: View {
    @ObservedObject var preferences: Preferences
    @ObservedObject var servers: MCPModel
    @ObservedObject var privacy: PrivacyModel
    let openBoard: (BoardPlace) -> Void
    @State private var group = "General"
    @State private var query = ""
    @AppStorage(TextSize.key) private var textSize = TextSize.standard

    /// What is searched for, word by word; empty when nothing is.
    private var words: [String] { query.lowercased().split(whereSeparator: \.isWhitespace).map(String.init) }

    var body: some View {
        Group {
            if let catalog = preferences.catalog {
                HStack(spacing: 0) {
                    Sidebar(sections: Section.all(in: catalog), selection: $group, query: $query)
                    Divider()
                    VStack(spacing: 0) {
                        if words.isEmpty { page(catalog) } else { results(catalog) }
                        Divider()
                        status
                    }
                }
            } else if preferences.failed {
                VStack(spacing: 14) {
                    ProblemLine(message: preferences.message)
                    Button("Reload") { Task { await preferences.reload() } }.buttonStyle(.secondary)
                }
                .padding(Metrics.gutter)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .ignoresSafeArea(.container, edges: .top)
        .tint(Palette.accent)
        .frame(minWidth: 760, minHeight: 480)
        // Not `followsTextSize()` around this view: the page and the search stay.
        .id(textSize)
    }

    private func page(_ catalog: Catalog) -> some View {
        let section = Section.all(in: catalog).first { $0.title == group }
            ?? Section(title: group, symbol: "circle.grid.2x2", about: "")
        return ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                PaneHeader(section: section) {
                    if group == MCPPane.title { MCPAddMenu(model: servers) }
                }
                if !catalog.service_here {
                    Card {
                        Label("The service runs elsewhere. Edit service settings on its host.", systemImage: "info.circle")
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .padding(12)
                    }
                }
                if group == MCPPane.title {
                    MCPPane(model: servers).disabled(!catalog.service_here)
                } else if group == PrivacyPane.title {
                    settings(catalog)
                    PrivacyPane(model: privacy, openBoard: openBoard)
                } else if group == Section.toolWriting {
                    settings(catalog)
                    HStack {
                        Text("The tools themselves are on the board.").font(Typeface.detail).foregroundStyle(.secondary)
                        Spacer()
                        Button("Show the Tools") { openBoard(.tools) }.buttonStyle(.secondary)
                    }
                    .padding(.horizontal, 4)
                } else {
                    settings(catalog)
                    if catalog.service_here { extras(catalog) }
                }
            }
            .padding(.horizontal, 28)
            .padding(.top, 40)
            .padding(.bottom, 24)
        }
        .id(group)
    }

    /// Every setting, and every page, that has all the words searched for.
    private func results(_ catalog: Catalog) -> some View {
        let words = words
        let chosen = catalog.settings.first { $0.name == "llm_provider" }?.value.text
        let found = catalog.settings.filter { $0.visible(in: catalog, provider: chosen) && $0.matches(words) }
        let local = LocalSetting.allCases.filter { $0.matches(words) }
        let sections = Section.all(in: catalog).filter { section in
            found.contains { $0.group == section.title } || (section.title == "General" && !local.isEmpty)
                || Setting.matches(words, in: [section.title, section.about])
        }
        return ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                if sections.isEmpty {
                    Text("No setting matches “\(query)”.")
                        .font(Typeface.body)
                        .foregroundStyle(.secondary)
                }
                ForEach(sections) { section in
                    VStack(alignment: .leading, spacing: 6) {
                        Button {
                            query = ""
                            group = section.title
                        } label: {
                            Label(section.title, systemImage: section.symbol)
                                .font(Typeface.button)
                                .foregroundStyle(Palette.accent)
                        }
                        .buttonStyle(.plain)
                        .help("Open \(section.title)")
                        .padding(.horizontal, 4)
                        let entries = found.filter { $0.group == section.title }
                        let here = section.title == "General" ? local : []
                        if entries.isEmpty && here.isEmpty {
                            Text(section.about)
                                .font(Typeface.detail)
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 4)
                        } else {
                            Card { rows(entries, local: here, catalog) }
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 28)
            .padding(.top, 40)
            .padding(.bottom, 24)
        }
        .id(preferences.revision)
        .allowsHitTesting(!preferences.busy)
    }

    /// Setting rows divided by hairlines, the ones kept on this Mac first.
    @ViewBuilder
    private func rows(_ entries: [Setting], local: [LocalSetting], _ catalog: Catalog) -> some View {
        ForEach(local) { setting in
            if setting != local.first { Divider().padding(.leading, 14) }
            setting.row
        }
        ForEach(entries) { entry in
            if !local.isEmpty || entry.id != entries.first?.id { Divider().padding(.leading, 14) }
            SettingRow(entry: entry, preferences: preferences)
                .disabled(!catalog.service_here && entry.scope == "service")
        }
    }

    /// What a page can do besides its settings.
    @ViewBuilder
    private func extras(_ catalog: Catalog) -> some View {
        let provider = catalog.settings.first { $0.name == "llm_provider" }?.value.text
        if group == "Model", provider == "chatgpt" {
            Card {
                SignInRow(
                    account: "ChatGPT", signedIn: catalog.chatgpt_signed_in, waiting: preferences.signingIn != nil,
                    signIn: preferences.signInWithChatGPT, cancel: preferences.cancelSignIn,
                    signOut: preferences.signOutOfChatGPT
                )
                .padding(14)
            }
        }
        if group == "Notifications" {
            ChannelTests(catalog: catalog, preferences: preferences)
            QuietHours(preview: catalog.quiet_hours)
        }
        if group == ChatApp.page {
            ChannelTests(catalog: catalog, chatAppsOnly: true, preferences: preferences)
        }
    }

    private func settings(_ catalog: Catalog) -> some View {
        // Provider- and engine-specific settings show only while selected.
        let chosen = catalog.settings.first { $0.name == "llm_provider" }?.value.text
        let entries = catalog.settings.filter { $0.group == group && $0.visible(in: catalog, provider: chosen) }
        let hasSections = entries.contains { $0.section != nil }
        return Group {
            if hasSections {
                let buckets = sectioned(entries)
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(buckets, id: \.title) { bucket in
                        VStack(alignment: .leading, spacing: 6) {
                            CardTitle(bucket.title)
                            Card {
                                rows(
                                    bucket.entries,
                                    local: group == "Voice" && bucket.title == "Speaking" ? LocalSetting.speaking : [],
                                    catalog)
                            }
                        }
                    }
                }
            } else {
                Card { rows(entries, local: group == "General" ? LocalSetting.general : [], catalog) }
            }
        }
        .id(preferences.revision)
        // Not .disabled: that would dim the whole page for the moment a save takes.
        .allowsHitTesting(!preferences.busy)
    }

    private func sectioned(_ entries: [Setting]) -> [(title: String, entries: [Setting])] {
        let order = ["Speaking", "Listening", "Conversation", "Audio", "Connection", "Model limits", "Files and tools"]
        let grouped = Dictionary(grouping: entries) { $0.section ?? "Other" }
        let known = order.compactMap { title in grouped[title].map { (title: title, entries: $0) } }
        let extras = grouped.keys.filter { !order.contains($0) }.sorted().compactMap { title in
            grouped[title].map { (title: title, entries: $0) }
        }
        return known + extras
    }

    @ViewBuilder
    private var status: some View {
        if !words.isEmpty {
            StatusBar(busy: preferences.busy, failed: preferences.failed, message: preferences.message)
        } else if group == MCPPane.title {
            StatusBar(busy: servers.busy || servers.testing != nil, failed: servers.failed, message: servers.message)
        } else if group == PrivacyPane.title, !privacy.message.isEmpty, !preferences.busy {
            StatusBar(busy: privacy.busy, failed: privacy.failed, message: privacy.message)
        } else {
            StatusBar(busy: preferences.busy, failed: preferences.failed, message: preferences.message,
                      progress: preferences.progress)
        }
    }
}

@MainActor
final class SettingsWindow {
    private let window: NSWindow
    private let preferences: Preferences
    private let servers: MCPModel
    private let privacy = PrivacyModel()

    init(apply: @escaping (String, String) async -> Void, openBoard: @escaping (BoardPlace) -> Void) {
        preferences = Preferences(apply: apply)
        // A server change is a service change: the same restart as a service setting.
        servers = MCPModel { await apply("service", "mcp_servers") }
        window = NSWindow(contentViewController: NSHostingController(
            rootView: SettingsView(preferences: preferences, servers: servers, privacy: privacy, openBoard: openBoard)))
        window.title = "Groot Settings"
        // The sidebar runs up under the window's buttons.
        window.styleMask.insert(.fullSizeContentView)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.setContentSize(NSSize(width: 860, height: 620))
        window.isReleasedWhenClosed = false
        window.center()
    }

    /// A speech model downloading after a voice change, shown in the status bar.
    func voiceSetup(_ setup: VoiceSetup) {
        preferences.failed = setup.failed
        preferences.message = setup.message
        preferences.progress = setup.ready || setup.failed ? nil : setup.percent.map { Double($0) / 100 }
        if setup.finished && !preferences.busy {
            Task { await preferences.reload() }
        }
    }

    func show() {
        if !window.isVisible && !preferences.busy {
            preferences.message = ""
            preferences.failed = false
            preferences.channelTests = [:]
            Task { await preferences.reload() }
            // Slower (it may ask the model provider): fills in the menus when it arrives.
            Task { await preferences.askSuggestions() }
        }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }
}
