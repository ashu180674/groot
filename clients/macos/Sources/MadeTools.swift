// Settings → Made by Groot: the small tools Groot wrote for itself, what each may
// reach and its script. It reads and changes them only through `groot tools`.
// Turning one on, going back and bringing one back can be done only here or in
// the CLI, never by the model.
import SwiftUI

struct MadeTool: Decodable, Identifiable {
    struct Timer: Decodable, Identifiable {
        let id, title, next: String
        let repeats: String?
        let paused: Bool
    }

    let id, name, purpose, script: String
    let on: Bool
    let sites, folders, uses: [String]
    let made: String
    let changed, lastRun: String?
    let runs: Int
    let lastError: String
    let canGoBack: Bool
    let timers: [Timer]

    enum CodingKeys: String, CodingKey {
        case id, name, purpose, script, on, sites, folders, uses, made, changed, runs, timers
        case lastRun = "last_run"
        case lastError = "last_error"
        case canGoBack = "can_go_back"
    }

    /// `exchange_rate` is "Exchange rate".
    var title: String { Self.words(name) }

    /// "Reads api.example.com · 12 runs, last 26 Dec, 09:14".
    var summary: String {
        let reach = sites + folders.map(Self.short)
        let reads = reach.isEmpty ? (uses.isEmpty ? "Reaches nothing" : "Uses Groot's own tools") : "Reads \(reach.joined(separator: ", "))"
        guard let lastRun else { return "\(reads) · not run yet" }
        let count = runs == 1 ? "1 run" : "\(runs) runs"
        return "\(reads) · \(count), last \(Self.moment(lastRun))"
    }

    /// Said when it can take something of yours to a website.
    var warning: String? { Self.warning(sites: sites, folders: folders, uses: uses) }

    static func warning(sites: [String], folders: [String], uses: [String]) -> String? {
        let yours = folders.map(short) + uses.map(words)
        guard !sites.isEmpty, !yours.isEmpty else { return nil }
        return "It can read \(yours.joined(separator: ", ")) and send requests to \(sites.joined(separator: ", "))."
    }

    /// `rules__schedule` is "schedule", `exchange_rate` is "Exchange rate".
    static func words(_ name: String) -> String {
        let own = name.components(separatedBy: "__").last ?? name
        let spaced = own.replacingOccurrences(of: "_", with: " ")
        return spaced.prefix(1).uppercased() + spaced.dropFirst()
    }

    static func short(_ folder: String) -> String { (folder as NSString).abbreviatingWithTildeInPath }

    static func moment(_ text: String) -> String {
        guard let date = ISODate.parse(text) else { return text }
        return date.formatted(.dateTime.day().month(.abbreviated).hour().minute())
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let both = warning(sites: ["api.example.com"], folders: [], uses: ["rules__schedule"])
        let checks = [
            ("a name in words", words("exchange_rate") == "Exchange rate"),
            ("a tool of Groot's without its server", words("rules__find_events") == "Find events"),
            ("a website and your data are named together", both == "It can read Schedule and send requests to api.example.com."),
            ("a website alone is no warning", warning(sites: ["a.example"], folders: [], uses: []) == nil),
            ("your data alone is no warning", warning(sites: [], folders: ["/x"], uses: ["rules__schedule"]) == nil),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") made tools: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}

private struct MadeListing: Decodable {
    struct Deleted: Decodable, Identifiable { let id, name: String }

    let tools: [MadeTool]
    let deleted: [Deleted]
    /// Why none of them can run on this machine; empty when they can.
    let whyNot: String

    enum CodingKeys: String, CodingKey {
        case tools, deleted
        case whyNot = "why_not"
    }
}

@MainActor
final class MadeToolsModel: ObservableObject {
    @Published var tools: [MadeTool] = []
    @Published var whyNot = ""
    @Published var loaded = false
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false
    /// Deleted a moment ago, still shown with Undo.
    @Published var deleted: MadeTool?
    private static let undoSeconds = 6.0

    func reload() async {
        if !loaded { failed = false }
        let output = await Groot.run(["tools", "--json"])
        guard output.status == 0,
              let listing = try? JSONDecoder().decode(MadeListing.self, from: Data(output.stdout.utf8))
        else { return fail("Couldn't load the tools Groot made. \(output.error)") }
        tools = listing.tools
        whyNot = listing.whyNot
        loaded = true
    }

    func turn(_ tool: MadeTool, on: Bool) { change([on ? "on" : "off", tool.id], done: on ? "On." : "Off.") }
    func goBack(_ tool: MadeTool) { change(["back", tool.id], done: "Back to the script before.") }
    func cancel(_ timer: MadeTool.Timer) { change(["cancel-timer", timer.id], done: "Timer cancelled.") }

    func remove(_ access: String, from tool: MadeTool) {
        change(["remove-access", tool.id, access], done: "\(tool.title) can no longer read \(MadeTool.short(access)), and is off.")
    }

    func delete(_ tool: MadeTool) {
        Task {
            guard await run(["delete", tool.id], done: "Deleted.") else { return }
            deleted = tool
            try? await Task.sleep(for: .seconds(Self.undoSeconds))
            if deleted?.id == tool.id { deleted = nil }
        }
    }

    func undoDelete() {
        guard let tool = deleted else { return }
        deleted = nil
        change(["restore", tool.id], done: "\(tool.title) is back.")
    }

    private func change(_ arguments: [String], done: String) {
        Task { _ = await run(arguments, done: done) }
    }

    private func run(_ arguments: [String], done: String) async -> Bool {
        busy = true
        failed = false
        defer { busy = false }
        let output = await Groot.run(["tools"] + arguments)
        if output.status == 0 { message = done } else { fail(output.error) }
        await reload()
        return output.status == 0
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

struct MadeToolsPane: View {
    static let title = "Made by Groot"
    static let about = "Small tools Groot wrote for you, and what each may reach."

    @ObservedObject var model: MadeToolsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if model.loaded && !model.whyNot.isEmpty {
                Label(model.whyNot, systemImage: "pause.circle")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .padding(.leading, 4)
            }
            Text(model.tools.count == 1 ? "1 tool" : "\(model.tools.count) tools")
                .font(Typeface.key)
                .foregroundStyle(.secondary)
                .padding(.leading, 4)
                .opacity(model.loaded ? 1 : 0)
            Card {
                if !model.loaded && model.failed {
                    HStack {
                        Text("Groot's service didn't answer.").font(Typeface.detail).foregroundStyle(.secondary)
                        Spacer()
                        Button("Try Again") { Task { await model.reload() } }.buttonStyle(.secondary)
                    }
                    .padding(14)
                } else if !model.loaded {
                    ProgressView().controlSize(.small).padding(14)
                } else if model.tools.isEmpty {
                    Text("None yet. When you ask for something Groot can't do, like “What's the rupee at against the dollar?”, it writes a small tool for it, asks you before it reads a new website or folder, and keeps it here for next time.")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(14)
                } else {
                    ForEach(model.tools) { tool in
                        if tool.id != model.tools.first?.id { Divider().padding(.leading, 14) }
                        MadeToolRow(tool: tool, model: model)
                    }
                }
            }
            if let deleted = model.deleted {
                HStack(spacing: 8) {
                    Text("Deleted \(deleted.title).").font(Typeface.detail).foregroundStyle(.secondary)
                    Button("Undo") { model.undoDelete() }
                        .buttonStyle(.plain)
                        .font(Typeface.button)
                        .foregroundStyle(Palette.accent)
                }
                .padding(.leading, 4)
            }
        }
        .task { await model.reload() }
    }
}

private struct MadeToolRow: View {
    let tool: MadeTool
    @ObservedObject var model: MadeToolsModel
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(tool.title).font(Typeface.body)
                    Text(tool.purpose).font(Typeface.detail).foregroundStyle(.secondary)
                    Text(tool.summary).font(Typeface.detail).foregroundStyle(.secondary)
                    if !tool.lastError.isEmpty {
                        Label("The last run failed (\(tool.lastError)). Ask Groot to fix it.", systemImage: "exclamationmark.circle")
                            .font(Typeface.detail)
                            .foregroundStyle(Palette.problem)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                Toggle(tool.title, isOn: Binding(get: { tool.on }, set: { model.turn(tool, on: $0) }))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
            }
            DisclosureGroup(isExpanded: $expanded) {
                details.padding(.top, 8)
            } label: {
                Text("Details")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .contentShape(Rectangle())
                    .onTapGesture { expanded.toggle() }
            }
        }
        .disabled(model.busy)
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let warning = tool.warning {
                Label(warning, systemImage: "exclamationmark.triangle")
                    .font(Typeface.detail)
                    .foregroundStyle(Palette.waiting)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 16, verticalSpacing: 8) {
                ForEach(tool.sites, id: \.self) { access("Website", $0, shown: $0) }
                ForEach(tool.folders, id: \.self) { access("Folder", $0, shown: MadeTool.short($0)) }
                if !tool.uses.isEmpty { row("Uses") { Text(tool.uses.map(MadeTool.words).joined(separator: ", ")) } }
                ForEach(tool.timers) { timer in
                    row("Timer") {
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(timer.title): \(timer.repeats ?? MadeTool.moment(timer.next))")
                                if timer.paused {
                                    Text("Stopped: the tool kept failing. Turn it off and on to try again.")
                                        .foregroundStyle(Palette.problem)
                                }
                            }
                            Spacer()
                            Button("Cancel Timer") { model.cancel(timer) }.buttonStyle(.secondary)
                        }
                    }
                }
                row("Made") {
                    Text(MadeTool.moment(tool.made) + (tool.changed.map { ", changed \(MadeTool.moment($0))" } ?? ""))
                }
            }
            ScriptView(script: tool.script)
            HStack(spacing: 10) {
                if tool.canGoBack {
                    Button("Go Back to the Script Before") { model.goBack(tool) }.buttonStyle(.secondary)
                }
                Spacer()
                IconButton(symbol: "trash", help: "Delete this tool and its timers") { model.delete(tool) }
            }
        }
    }

    private func access(_ kind: String, _ access: String, shown: String) -> some View {
        row(kind) {
            HStack(spacing: 10) {
                Text(shown).textSelection(.enabled)
                Spacer()
                Button("Remove") { model.remove(access, from: tool) }
                    .buttonStyle(.secondary)
                    .help("Takes this away and turns the tool off")
            }
        }
    }

    private func row(_ name: String, @ViewBuilder content: () -> some View) -> some View {
        GridRow {
            Text(name).foregroundStyle(.secondary).gridColumnAlignment(.trailing)
            content().frame(maxWidth: .infinity, alignment: .leading)
        }
        .font(Typeface.detail)
    }
}

/// A script to read: as it is kept, never edited here.
struct ScriptView: View {
    let script: String

    var body: some View {
        ScrollView([.horizontal, .vertical]) {
            Text(script)
                .font(.system(size: 11, design: .monospaced))
                .textSelection(.enabled)
                .fixedSize()
                .padding(10)
        }
        .defaultScrollAnchor(.topLeading)
        .frame(maxHeight: 220)
        .background(RoundedRectangle(cornerRadius: Metrics.fieldRadius, style: .continuous).fill(Palette.wash))
    }
}
