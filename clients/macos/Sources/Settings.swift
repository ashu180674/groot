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
    let settings: [Setting]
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
    let in_env_file, from_environment: Bool
    let `default`: JSONValue?

    var id: String { name }
    var initial: String { kind == "secret" ? "" : value.text }
    var typed: Bool { !["bool", "choice", "multiselect"].contains(kind) }
    var resettable: Bool { in_env_file && `default` != nil }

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
        if name == "notify_channel" { return "Notification channels" }
        var words = name.split(separator: "_").map(String.init)
        if words.count > 1, words.first == group.lowercased(), words.dropFirst() != ["enabled"] {
            words.removeFirst()
        }
        let text = words.map { Self.spelled[$0] ?? $0 }.joined(separator: " ")
        return text.prefix(1).uppercased() + text.dropFirst()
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

    static let known = [
        Section(title: "General", symbol: "gearshape", about: "How Groot looks, your time zone, and what it remembers of your talks."),
        Section(title: "Model", symbol: "sparkles", about: "Which model answers, and how hard it works."),
        Section(title: TokensPane.title, symbol: "chart.bar.xaxis", about: "Model usage recorded by the local Groot service."),
        Section(title: MemoryPane.title, symbol: "brain", about: MemoryPane.about),
        Section(title: MadeToolsPane.title, symbol: "wand.and.stars", about: MadeToolsPane.about),
        Section(title: "Google", symbol: "calendar", about: "The assistant's Google account: calendars and mail."),
        Section(title: "Holds", symbol: "calendar.badge.clock", about: "Time Groot proposes to keep free on your calendar."),
        Section(title: "Schedule", symbol: "clock", about: "Briefings, alerts and how long mail records stay."),
        Section(title: "Notifications", symbol: "bell", about: "Where briefings, alerts and reminders reach you."),
        Section(title: "Voice", symbol: "waveform", about: "How Groot listens and speaks."),
        Section(title: MCPPane.title, symbol: "puzzlepiece.extension", about: MCPPane.about),
        Section(title: "Service", symbol: "network", about: "Where the service runs and listens."),
        Section(title: "Advanced", symbol: "slider.horizontal.3", about: "Where Groot keeps its data and registry."),
    ]

    static func all(in catalog: Catalog) -> [Section] {
        let groups = catalog.settings.map(\.group).reduce(into: [MCPPane.title, MemoryPane.title, MadeToolsPane.title, TokensPane.title]) { seen, group in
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

    /// Sends a test message to every selected channel, as `groot notify-test`.
    func testNotifications() {
        busy = true
        failed = false
        message = "Sending a test message…"
        Task {
            defer { busy = false }
            let output = await Groot.run(["notify-test"])
            failed = output.status != 0
            message = failed ? output.error : output.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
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
                .frame(width: 90)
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

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 8) {
                Seedling(state: .idle, t: 0)
                    .scaleEffect(26 / Seedling.size)
                    .frame(width: 26, height: 26)
                Text("Settings").font(Typeface.title)
            }
            .padding(.horizontal, 6)
            .padding(.bottom, 12)
            ForEach(sections) { section in
                SidebarRow(section: section, selected: section.title == selection) {
                    selection = section.title
                }
            }
            Spacer()
        }
        .padding(.top, 44)
        .padding(.horizontal, 10)
        .frame(width: 196)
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
            .frame(height: 30)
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

/// The line along the bottom: what is happening, or what went wrong.
private struct StatusBar: View {
    let busy: Bool
    let failed: Bool
    let message: String
    var idle = "Changes restart the affected local services."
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
            Spacer()
        }
        .padding(.horizontal, 20)
        .frame(minHeight: 38)
    }
}

private struct SettingsView: View {
    @ObservedObject var preferences: Preferences
    @ObservedObject var servers: MCPModel
    @ObservedObject var memory: MemoryModel
    @ObservedObject var made: MadeToolsModel
    @State private var group = "General"

    var body: some View {
        Group {
            if let catalog = preferences.catalog {
                HStack(spacing: 0) {
                    Sidebar(sections: Section.all(in: catalog), selection: $group)
                    Divider()
                    VStack(spacing: 0) {
                        page(catalog)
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
                } else if group == TokensPane.title {
                    if catalog.service_here { TokensPane() }
                } else if group == MemoryPane.title {
                    MemoryPane(model: memory)
                } else if group == MadeToolsPane.title {
                    settings(catalog)
                    MadeToolsPane(model: made)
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
            HStack {
                Spacer()
                Button("Send a Test", action: preferences.testNotifications)
                    .buttonStyle(.secondary)
                    .disabled(preferences.busy)
                    .help("One message to every selected channel")
            }
        }
    }

    private func settings(_ catalog: Catalog) -> some View {
        // Provider- and engine-specific settings show only while selected.
        let chosen = catalog.settings.first { $0.name == "llm_provider" }?.value.text
        let entries = catalog.settings.filter { $0.group == group && $0.visible(in: catalog, provider: chosen) }
        let local = group == "General"
        let hasSections = entries.contains { $0.section != nil }
        return Group {
            if hasSections {
                let buckets = sectioned(entries)
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(buckets, id: \.title) { bucket in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(bucket.title)
                                .font(Typeface.detail.weight(.semibold))
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 4)
                            Card {
                                ForEach(bucket.entries) { entry in
                                    if entry.id != bucket.entries.first?.id { Divider().padding(.leading, 14) }
                                    SettingRow(entry: entry, preferences: preferences)
                                        .disabled(!catalog.service_here && entry.scope == "service")
                                }
                            }
                        }
                    }
                }
            } else {
                Card {
                    if local { AppearanceRow() }
                    ForEach(entries) { entry in
                        if local || entry.id != entries.first?.id { Divider().padding(.leading, 14) }
                        SettingRow(entry: entry, preferences: preferences)
                            .disabled(!catalog.service_here && entry.scope == "service")
                    }
                }
            }
        }
        .id(preferences.revision)
        // Not .disabled: that would dim the whole page for the moment a save takes.
        .allowsHitTesting(!preferences.busy)
    }

    private func sectioned(_ entries: [Setting]) -> [(title: String, entries: [Setting])] {
        let order = ["Speaking", "Listening", "Conversation", "Audio"]
        let grouped = Dictionary(grouping: entries) { $0.section ?? "Other" }
        let known = order.compactMap { title in grouped[title].map { (title: title, entries: $0) } }
        let extras = grouped.keys.filter { !order.contains($0) }.sorted().compactMap { title in
            grouped[title].map { (title: title, entries: $0) }
        }
        return known + extras
    }

    @ViewBuilder
    private var status: some View {
        if group == MCPPane.title {
            StatusBar(busy: servers.busy || servers.testing != nil, failed: servers.failed, message: servers.message)
        } else if group == TokensPane.title {
            StatusBar(busy: false, failed: false, message: "", idle: "Local counts only. Provider billing and limits may differ.")
        } else if group == MemoryPane.title {
            StatusBar(
                busy: memory.busy, failed: memory.failed, message: memory.message,
                idle: "What you add here applies from the next question.")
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
    private let memory = MemoryModel()
    private let made = MadeToolsModel()

    init(apply: @escaping (String, String) async -> Void) {
        preferences = Preferences(apply: apply)
        // A server change is a service change: the same restart as a service setting.
        servers = MCPModel { await apply("service", "mcp_servers") }
        window = NSWindow(contentViewController: NSHostingController(
            rootView: SettingsView(preferences: preferences, servers: servers, memory: memory, made: made)))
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
            Task { await preferences.reload() }
            // Slower (it may ask the model provider): fills in the menus when it arrives.
            Task { await preferences.askSuggestions() }
        }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }
}
