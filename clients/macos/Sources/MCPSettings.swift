// Settings → MCP Servers: every server Groot uses, its own and the ones you add,
// one card each. The CLI (`groot mcp`) owns the registry, validation and secrets:
// this pane only shows what it lists and sends what you type. Secret values
// travel only on stdin and are never read back, only their names.
import SwiftUI

struct MCPServerRow: Decodable, Identifiable {
    let name: String
    let added, enabled, required: Bool
    /// The Groot server that alone talks to this one (Google sits behind rules).
    let behind: String?
    /// Where its token comes from ("google", or "oauth": its own browser
    /// sign-in), and whether that sign-in is done.
    let auth: String?
    let signed_in: Bool?
    let kind, target: String
    let command: String?
    let args: [String]
    let url: String?
    let env, headers: [String]
    let permission: String
    let tool_permissions: [String: String]
    /// What the morning briefing asks it.
    let briefing: [MCPBriefing]

    var id: String { name }
}

struct MCPBriefing: Decodable, Identifiable {
    let title, tool: String

    var id: String { title }
}

struct MCPPreset: Decodable, Identifiable {
    let name, title, about, docs: String
    let command: String?
    let args: [String]
    let url: String?
    let env, headers: [String]
    let hints: [String: String]
    let auth: String?

    var id: String { name }
}

struct MCPTool: Decodable, Identifiable {
    let name, description, level: String
    let says_read_only: Bool

    var id: String { name }
}

struct MCPReport: Decodable {
    let name: String
    let problem: String?
    let tools: [MCPTool]
    let skipped: [String]
}

/// A server being added or edited. Secrets left blank keep what is saved.
struct MCPDraft {
    struct Secret: Identifiable {
        let id = UUID()
        var key: String
        var value = ""
        var hint = ""
        /// Saved before: blank keeps it.
        var saved = false
    }

    var name = ""
    var isURL = false
    var commandLine = ""
    var url = ""
    /// The web address signs in through the browser (OAuth) instead of a token.
    var signsIn = false
    var secrets: [Secret] = []
    var editing = false
    var docs: String?
    var about: String?

    init() {}

    init(preset: MCPPreset) {
        name = preset.name
        isURL = preset.url != nil
        commandLine = ([preset.command ?? ""] + preset.args).joined(separator: " ")
        url = preset.url ?? ""
        signsIn = preset.auth == "oauth"
        secrets = (preset.env + preset.headers).map { Secret(key: $0, hint: preset.hints[$0] ?? "") }
        docs = preset.docs
        about = preset.about
    }

    init(server: MCPServerRow) {
        name = server.name
        isURL = server.kind == "url"
        commandLine = ([server.command ?? ""] + server.args).joined(separator: " ")
        url = server.url ?? ""
        signsIn = server.auth == "oauth"
        secrets = (server.env + server.headers).map { Secret(key: $0, saved: true) }
        editing = true
    }

    /// What `groot mcp save` reads: null keeps a saved secret.
    var json: String? {
        let words = commandLine.split(whereSeparator: \.isWhitespace).map(String.init)
        // NSNull becomes JSON null: keep the value already saved under that name.
        var secretsJSON: [String: Any] = [:]
        for secret in secrets where !secret.key.trimmingCharacters(in: .whitespaces).isEmpty {
            let key = secret.key.trimmingCharacters(in: .whitespaces)
            secretsJSON[key] = secret.value.isEmpty && secret.saved ? NSNull() : secret.value
        }
        let body: [String: Any] = [
            "name": name.trimmingCharacters(in: .whitespaces),
            "command": isURL ? NSNull() : (words.first ?? ""),
            "args": isURL ? [] : Array(words.dropFirst()),
            "url": isURL ? url.trimmingCharacters(in: .whitespaces) : NSNull(),
            "env": isURL ? [:] : secretsJSON,
            "headers": isURL ? secretsJSON : [:],
            "auth": isURL && signsIn ? "oauth" : NSNull(),
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return nil }
        return String(data: data, encoding: .utf8)
    }
}

@MainActor
final class MCPModel: ObservableObject {
    @Published var servers: [MCPServerRow] = []
    @Published var presets: [MCPPreset] = []
    @Published var reports: [String: MCPReport] = [:]
    @Published var testing: String?
    @Published var draft: MCPDraft?
    /// A question for the morning briefing being written.
    @Published var briefingDraft: MCPBriefingDraft?
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false
    /// The browser sign-in under way, so it can be cancelled.
    @Published var signingIn: Process?
    /// Restarts the service so a change takes effect.
    let apply: () async -> Void

    init(apply: @escaping () async -> Void) { self.apply = apply }

    func reload() async {
        let list = await Groot.run(["mcp", "list", "--json"])
        let ready = await Groot.run(["mcp", "presets"])
        guard list.status == 0,
              let rows = try? JSONDecoder().decode([MCPServerRow].self, from: Data(list.stdout.utf8))
        else {
            fail("Unable to load MCP servers. \(list.error)")
            return
        }
        servers = rows
        presets = (try? JSONDecoder().decode([MCPPreset].self, from: Data(ready.stdout.utf8))) ?? []
    }

    func turn(_ server: MCPServerRow, on: Bool) {
        change(["mcp", on ? "on" : "off", server.name], done: "\(server.name) turned \(on ? "on" : "off").")
    }

    func remove(_ server: MCPServerRow) {
        reports[server.name] = nil
        change(["mcp", "remove", server.name], done: "\(server.name) removed.")
    }

    func setLevel(_ server: MCPServerRow, tool: String, level: String) {
        change(["mcp", "level", server.name, tool, level], done: "\(tool) set.") { [weak self] in
            await self?.test(server.name)
        }
    }

    /// Adds a ready-made Google server, and those that go with it, then signs in.
    func connect(_ preset: MCPPreset) {
        change(["mcp", "connect", preset.name], done: "\(preset.title) added.") { [weak self] in
            if self?.servers.first(where: { $0.name == preset.name })?.signed_in != true {
                self?.signIn(to: preset.name)
            }
        }
    }

    func save(_ draft: MCPDraft) {
        guard let json = draft.json else { return fail("The server could not be encoded.") }
        let name = draft.name.trimmingCharacters(in: .whitespaces)
        let signIn = draft.isURL && draft.signsIn
        let done = signIn ? "\(name) saved." : "\(name) saved. Test it to choose what runs at once."
        change(["mcp", "save"], input: json, done: done) { [weak self] in
            self?.draft = nil
            // Straight to the browser: nothing to do in a terminal.
            if signIn, self?.servers.first(where: { $0.name == name })?.signed_in != true {
                self?.signIn(to: name)
            }
        }
    }

    func brief(_ draft: MCPBriefingDraft) {
        let given = draft.arguments
            .map { ($0.key.trimmingCharacters(in: .whitespaces), $0.value) }
            .filter { !$0.0.isEmpty }
            .map { "\($0.0)=\($0.1)" }
        let title = draft.title.trimmingCharacters(in: .whitespaces)
        change(["mcp", "brief", "--", draft.server, draft.tool, title] + given, done: "\(title) is in the morning briefing.") {
            [weak self] in self?.briefingDraft = nil
        }
    }

    func unbrief(_ server: MCPServerRow, _ entry: MCPBriefing) {
        change(["mcp", "unbrief", "--", server.name, entry.title], done: "\(entry.title) is out of the morning briefing.")
    }

    func test(_ name: String) async {
        testing = name
        defer { testing = nil }
        let output = await Groot.run(["mcp", "tools", name, "--json"])
        guard output.status == 0,
              let report = try? JSONDecoder().decode(MCPReport.self, from: Data(output.stdout.utf8))
        else { return fail("Unable to test \(name). \(output.error)") }
        reports[name] = report
    }

    /// Google's own sign-in, in the browser, as `groot google-login`.
    func signInWithGoogle() {
        browserSignIn(
            ["google-login"], account: "Google",
            waiting: "Finish signing in to the assistant's Google account in your browser…")
    }

    /// Your server's own sign-in, in the browser, as `groot mcp login NAME`;
    /// once it is done, the service restarts with it and its tools are listed.
    func signIn(to name: String) {
        browserSignIn(
            ["mcp", "login", name], account: name,
            waiting: "Finish signing in to \(name) in your browser…"
        ) { [weak self] in await self?.test(name) }
    }

    func signOut(of name: String) {
        reports[name] = nil
        change(["mcp", "logout", name], done: "Signed out of \(name).")
    }

    private func browserSignIn(
        _ args: [String], account: String, waiting: String, then: (() async -> Void)? = nil
    ) {
        failed = false
        message = waiting
        Task {
            let output = await Groot.run(args, started: { [weak self] in self?.signingIn = $0 })
            let cancelled = signingIn == nil
            signingIn = nil
            if cancelled { return }
            guard output.status == 0 else { return fail("\(account) sign-in failed. \(output.error)") }
            await apply()
            await reload()
            message = "Signed in to \(account)."
            await then?()
        }
    }

    func cancelSignIn() {
        let process = signingIn
        signingIn = nil
        process?.terminate()
        message = "Sign-in cancelled."
    }

    private func change(
        _ args: [String], input: String? = nil, done: String, then: (() async -> Void)? = nil
    ) {
        busy = true
        failed = false
        message = "Saving…"
        Task {
            defer { busy = false }
            let output = await Groot.run(args, input: input)
            guard output.status == 0 else { return fail(output.error) }
            await apply()
            await reload()
            message = done
            await then?()
        }
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

struct MCPPane: View {
    static let title = "MCP Servers"
    static let about = "Every server Groot uses: its own, and the ones you add."

    @ObservedObject var model: MCPModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label {
                Text("Every tool from a server you add asks you first. After Test, choose which only read and may run at once. Results always count as other people's text.")
                    .fixedSize(horizontal: false, vertical: true)
            } icon: {
                Image(systemName: "hand.raised").foregroundStyle(Palette.accent)
            }
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            ForEach(model.servers) { server in
                MCPServerView(server: server, model: model)
            }
        }
        // Not .disabled: that would dim the whole page for the moment a change takes.
        .allowsHitTesting(!model.busy)
        .task { await model.reload() }
        .sheet(isPresented: Binding(get: { model.draft != nil }, set: { if !$0 { model.draft = nil } })) {
            if let draft = model.draft { MCPEditor(draft: draft, model: model) }
        }
        .sheet(isPresented: Binding(get: { model.briefingDraft != nil }, set: { if !$0 { model.briefingDraft = nil } })) {
            if let draft = model.briefingDraft { MCPBriefingEditor(draft: draft, model: model) }
        }
    }
}

/// Adding a server: a ready-made one, or your own.
struct MCPAddMenu: View {
    @ObservedObject var model: MCPModel

    var body: some View {
        Menu {
            ForEach(model.presets) { preset in
                // Google's need nothing filled in: straight to the sign-in.
                Button(preset.title) {
                    if preset.auth == "google" { model.connect(preset) } else { model.draft = MCPDraft(preset: preset) }
                }
            }
            Divider()
            Button("Custom…") { model.draft = MCPDraft() }
        } label: {
            Label("Add Server", systemImage: "plus")
        }
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .buttonStyle(.secondary)
        .fixedSize()
        .disabled(model.busy)
    }
}

private struct MCPServerView: View {
    let server: MCPServerRow
    @ObservedObject var model: MCPModel

    var body: some View {
        Card {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .center, spacing: 8) {
                    Text(server.name).font(Typeface.title)
                    Tag(server.added ? "Yours" : "Groot's own")
                    Spacer()
                    actions
                    Toggle(server.name, isOn: Binding(
                        get: { server.enabled }, set: { model.turn(server, on: $0) }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .disabled(server.required)
                    .help(server.required ? "\(server.behind ?? "Groot") needs it, so it stays on." : "")
                    .padding(.leading, 4)
                }
                Text(server.target)
                    .font(Typeface.detail.monospaced())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                if let front = server.behind {
                    Text("Only the \(front) server talks to it and passes on what your rules allow. Its tools are never offered to the model.")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if server.auth == "google", server.added {
                    Text("Google Drive, Docs and Sheets share one sign-in, apart from calendar and mail. Every change to a file asks you first.")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    SignInRow(
                        account: "Google", signedIn: server.signed_in == true, waiting: model.signingIn != nil,
                        signIn: { model.signIn(to: server.name) }, cancel: model.cancelSignIn,
                        signOut: { model.signOut(of: server.name) }
                    )
                    .padding(.top, 4)
                } else if server.auth == "google" {
                    SignInRow(
                        account: "Google", signedIn: server.signed_in == true, waiting: model.signingIn != nil,
                        signIn: model.signInWithGoogle, cancel: model.cancelSignIn
                    )
                    .padding(.top, 4)
                } else if server.auth == "oauth" {
                    SignInRow(
                        account: server.name, signedIn: server.signed_in == true, waiting: model.signingIn != nil,
                        signIn: { model.signIn(to: server.name) }, cancel: model.cancelSignIn,
                        signOut: { model.signOut(of: server.name) }
                    )
                    .padding(.top, 4)
                }
                ForEach(server.briefing) { entry in
                    HStack(spacing: 6) {
                        Image(systemName: "sunrise").foregroundStyle(Palette.accent)
                        Text("In the morning briefing: \(entry.title)")
                        Text(entry.tool).font(Typeface.detail.monospaced())
                        Spacer()
                        IconButton(symbol: "minus", help: "Take \(entry.title) out of the briefing") {
                            model.unbrief(server, entry)
                        }
                    }
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                }
            }
            .padding(14)
            if let report = model.reports[server.name] {
                Divider()
                MCPToolsView(server: server, report: report, model: model).padding(14)
            }
        }
    }

    /// What can be done with the server, before its switch.
    @ViewBuilder
    private var actions: some View {
        if server.added {
            IconButton(symbol: "trash", help: "Remove \(server.name)") { model.remove(server) }
            // Nothing in a Google one is the user's to fill in.
            if server.auth != "google" {
                Button("Edit") { model.draft = MCPDraft(server: server) }.buttonStyle(.secondary)
            }
        }
        if server.behind == nil {
            Button(model.testing == server.name ? "Testing…" : "Test") {
                Task { await model.test(server.name) }
            }
            .buttonStyle(.secondary)
            .disabled(model.testing != nil)
        }
    }
}

/// Whether an account is signed in to, and the button to do it.
struct SignInRow: View {
    let account: String
    let signedIn: Bool
    /// The browser sign-in is under way.
    let waiting: Bool
    let signIn: () -> Void
    let cancel: () -> Void
    var signOut: (() -> Void)?

    var body: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(signedIn ? Palette.accent : Palette.problem)
                .frame(width: 7, height: 7)
            Text(signedIn ? "Signed in to \(account)" : "Not signed in")
                .font(Typeface.detail)
                .foregroundStyle(signedIn ? Color.secondary : Palette.problem)
            Spacer()
            if waiting {
                Button("Cancel Sign-In", action: cancel).buttonStyle(.secondary)
            } else {
                if signedIn, let signOut {
                    Button("Sign Out", action: signOut).buttonStyle(.secondary)
                }
                Button(signedIn ? "Sign In Again" : "Sign in with \(account)", action: signIn)
                    .buttonStyle(signedIn ? .secondary : .primary)
            }
        }
    }
}

private struct MCPToolsView: View {
    let server: MCPServerRow
    let report: MCPReport
    @ObservedObject var model: MCPModel

    private static let levels = [
        ("read", "Runs at once (only reads)"),
        ("reversible_write", "Asks me first"),
        ("irreversible_write", "Asks me first (can't undo)"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let problem = report.problem {
                ProblemLine(message: "Didn't start: \(problem)")
            } else if report.tools.isEmpty {
                Text("It offers no tools.").font(Typeface.detail).foregroundStyle(.secondary)
            } else {
                Text(report.tools.count == 1 ? "1 tool" : "\(report.tools.count) tools")
                    .font(Typeface.key)
                    .foregroundStyle(.secondary)
            }
            ForEach(report.tools) { tool in
                HStack(alignment: .center, spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(tool.name).font(Typeface.body.monospaced())
                            if tool.says_read_only { Tag("says read-only") }
                        }
                        Text(tool.description)
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    Spacer(minLength: 8)
                    if server.added, tool.level == "read" {
                        IconButton(symbol: "sunrise", help: "Ask this in the morning briefing") {
                            model.failed = false
                            model.briefingDraft = MCPBriefingDraft(server: server.name, tool: tool.name)
                        }
                    }
                    if server.added {
                        Picker(tool.name, selection: Binding(
                            get: { tool.level },
                            set: { model.setLevel(server, tool: tool.name, level: $0) }
                        )) {
                            ForEach(Self.levels, id: \.0) { Text($0.1).tag($0.0) }
                        }
                        .labelsHidden()
                        .fixedSize()
                    } else {
                        Tag(tool.level)
                    }
                }
            }
            if !report.skipped.isEmpty {
                Text("Skipped (names models can't use): \(report.skipped.joined(separator: ", "))")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
            }
        }
    }
}

/// A question the morning briefing asks one of your servers.
struct MCPBriefingDraft {
    struct Argument: Identifiable {
        let id = UUID()
        var key = ""
        var value = ""
    }

    let server, tool: String
    var title = ""
    var arguments = [Argument()]
}

private struct MCPBriefingEditor: View {
    @State var draft: MCPBriefingDraft
    @ObservedObject var model: MCPModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Ask in the morning briefing").font(Typeface.field)
                Text("Every morning Groot runs \(draft.tool) on \(draft.server) with exactly this and puts what it says in the briefing.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Field("What the briefing calls it") {
                TextField("Weather", text: $draft.title).grootField()
            }
            Field("What the tool is given") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach($draft.arguments) { $argument in
                        HStack(spacing: 8) {
                            TextField("name, like query", text: $argument.key)
                                .font(Typeface.body.monospaced())
                                .grootField()
                                .frame(width: 190)
                            TextField("value", text: $argument.value).grootField()
                            IconButton(symbol: "minus", help: "Remove this value") {
                                draft.arguments.removeAll { $0.id == argument.id }
                            }
                        }
                    }
                    Button {
                        draft.arguments.append(.init())
                    } label: {
                        Label("Add a value", systemImage: "plus")
                    }
                    .buttonStyle(.secondary)
                }
            }
            EditorFooter(
                model: model, complete: !draft.title.trimmingCharacters(in: .whitespaces).isEmpty,
                dismiss: { dismiss() }, save: { model.brief(draft) })
        }
        .padding(24)
        .frame(width: 580)
        .tint(Palette.accent)
    }
}

/// The end of a form: what went wrong, then Cancel and Save.
private struct EditorFooter: View {
    @ObservedObject var model: MCPModel
    /// Whether everything it needs is filled in.
    var complete = true
    let dismiss: () -> Void
    let save: () -> Void

    var body: some View {
        if model.failed, !model.message.isEmpty {
            ProblemLine(message: model.message)
        }
        HStack(spacing: 8) {
            Spacer()
            if model.busy { ProgressView().controlSize(.small).padding(.trailing, 6) }
            Button("Cancel", action: dismiss)
                .buttonStyle(.secondary)
                .keyboardShortcut(.cancelAction)
            Button("Save", action: save).buttonStyle(.primary).disabled(model.busy || !complete)
        }
    }
}

private struct MCPEditor: View {
    @State var draft: MCPDraft
    @ObservedObject var model: MCPModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text(draft.editing ? "Edit \(draft.name)" : "Add an MCP server").font(Typeface.field)
                if let about = draft.about {
                    Text(about).font(Typeface.detail).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let docs = draft.docs, let link = URL(string: docs) {
                    Link("Read about it before adding", destination: link)
                        .font(Typeface.detail)
                        .foregroundStyle(Palette.accent)
                        .help(docs)
                }
            }
            Field("Name") {
                TextField("lowercase, like jira", text: $draft.name).grootField().disabled(draft.editing)
            }
            Field("Runs as") {
                Picker("Runs as", selection: $draft.isURL) {
                    Text("A command on this Mac").tag(false)
                    Text("A web address").tag(true)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .fixedSize()
            }
            Field(draft.isURL ? "Address" : "Command") {
                if draft.isURL {
                    TextField("https://…", text: $draft.url).grootField()
                    Toggle(isOn: $draft.signsIn) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Signs in through the browser")
                            Text("For servers that ask you to log in (OAuth) instead of a token. Saving opens your browser to sign in.")
                                .font(Typeface.detail)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .toggleStyle(.checkbox)
                    .padding(.top, 4)
                } else {
                    TextField("npx -y some-mcp-server", text: $draft.commandLine)
                        .font(Typeface.body.monospaced())
                        .grootField()
                }
            }
            Field(draft.isURL ? "Headers, sent with every request" : "Environment: tokens and settings") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach($draft.secrets) { $secret in
                        HStack(spacing: 8) {
                            TextField("NAME", text: $secret.key)
                                .font(Typeface.body.monospaced())
                                .grootField()
                                .frame(width: 190)
                                .disabled(secret.saved)
                            SecureField(secret.saved ? "Saved · type to replace" : secret.hint, text: $secret.value)
                                .grootField()
                            IconButton(symbol: "minus", help: "Remove this value") {
                                draft.secrets.removeAll { $0.id == secret.id }
                            }
                        }
                    }
                    Button {
                        draft.secrets.append(.init(key: ""))
                    } label: {
                        Label("Add a value", systemImage: "plus")
                    }
                    .buttonStyle(.secondary)
                    Text("Kept only in ~/.groot/servers.toml (owner-only) and never shown again.")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                }
            }
            EditorFooter(model: model, dismiss: { dismiss() }, save: { model.save(draft) })
        }
        .padding(24)
        .frame(width: 580)
        .tint(Palette.accent)
    }
}

/// A labelled part of a form: the label small above, the control below.
private struct Field<Content: View>: View {
    let label: String
    @ViewBuilder let content: Content

    init(_ label: String, @ViewBuilder content: () -> Content) {
        self.label = label
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(Typeface.detail.weight(.medium)).foregroundStyle(.secondary)
            content
        }
    }
}
