// The board's Activity: what Groot's tools returned, what it changed, and the tokens
// it used (Tokens.swift). It only shows: a change is taken back where it was made.
import SwiftUI

enum ActivityKind: String, CaseIterable, Identifiable {
    case outputs, changes, tokens

    var id: String { rawValue }
    var title: String { rawValue.prefix(1).uppercased() + rawValue.dropFirst() }
}

@MainActor
final class ActivityModel: ObservableObject {
    @Published var kind = ActivityKind.outputs
    let outputs = OutputsModel()
    let changes = ChangesModel()
    let tokens = TokensModel()

    func reload() async {
        switch kind {
        case .outputs: await outputs.reload()
        case .changes: await changes.reload()
        case .tokens: await tokens.reload()
        }
    }
}

struct ActivityView: View {
    @ObservedObject var model: ActivityModel

    var body: some View {
        VStack(spacing: 12) {
            HStack(spacing: 8) {
                Picker("Show", selection: $model.kind) {
                    ForEach(ActivityKind.allCases) { Text($0.title).tag($0) }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .fixedSize()
                Spacer(minLength: 0)
                IconButton(symbol: "arrow.clockwise", help: "Look again") { Task { await model.reload() } }
            }
            .padding(.horizontal, 14)
            switch model.kind {
            case .outputs: OutputsView(model: model.outputs)
            case .changes: ChangesView(model: model.changes)
            case .tokens: TokensView(model: model.tokens)
            }
        }
        .onChange(of: model.kind) { Task { await model.reload() } }
    }
}

/// How far back to look.
struct DaysPicker: View {
    /// What one day is called.
    let first: String
    @Binding var days: Int

    var body: some View {
        Picker("Period", selection: $days) {
            Text(first).tag(1)
            Text("7 days").tag(7)
            Text("30 days").tag(30)
        }
        .labelsHidden()
        .pickerStyle(.segmented)
        .fixedSize()
    }
}

// MARK: - Outputs

/// What a tool returned to Groot for a question of yours, as the timeline kept it.
struct ToolOutput: Decodable, Identifiable {
    let id, at, tool, question: String
    let failed: Bool
    let arguments: JSONTree
    let blocks: [BoardBlock]

    var title: String { tool.prefix(1).uppercased() + tool.dropFirst() }

    var when: String { ISODate.parse(at).map(BoardCard.moment) ?? at }

    /// Which made tool this was, if one.
    var madeTool: String? {
        guard tool == "run made tool", case .object(let fields) = arguments,
              case .string(let name)? = fields.first(where: { $0.0 == "name" })?.1
        else { return nil }
        return name
    }

    func mentions(_ words: String) -> Bool {
        words.isEmpty || [tool, question, madeTool ?? ""].contains { $0.localizedCaseInsensitiveContains(words) }
    }
}

@MainActor
final class OutputsModel: ObservableObject {
    @Published private(set) var all: [ToolOutput] = []
    @Published private(set) var loaded = false
    @Published private(set) var problem = ""
    @Published var words = ""
    /// As long as the timeline keeps them by default, and as many questions back.
    private static let window = ["--hours", "168", "--limit", "100"]

    func reload() async {
        let output = await Groot.run(["timeline", "--outputs", "--json"] + Self.window)
        guard output.status == 0,
              let found = try? JSONDecoder().decode([ToolOutput].self, from: Data(output.stdout.utf8))
        else { return problem = "Couldn't load what the tools returned. \(output.error)" }
        all = found
        problem = ""
        loaded = true
    }
}

struct OutputsView: View {
    @ObservedObject var model: OutputsModel

    var body: some View {
        let found = model.all.filter { $0.mentions(model.words) }
        LibraryList(problem: model.problem) {
            TextField("Filter by tool or question", text: $model.words).grootField()
            if model.loaded, found.isEmpty {
                LibraryNote(model.all.isEmpty ? "No tool has returned anything in the last week." : "None of them.")
            }
            LazyVStack(spacing: 10) {
                ForEach(found) { OutputView(output: $0) }
            }
        }
    }
}

struct OutputView: View {
    let output: ToolOutput
    @State var isOpen = false

    var body: some View {
        BoardSheet {
            Button { isOpen.toggle() } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(output.madeTool.map(MadeTool.words) ?? output.title).font(Typeface.button)
                            if output.failed { Image(systemName: "exclamationmark.circle").font(Typeface.detail).foregroundStyle(Palette.problem) }
                        }
                        if !output.question.isEmpty {
                            Text("“\(output.question)”").font(Typeface.detail).foregroundStyle(.secondary).lineLimit(isOpen ? nil : 1)
                        }
                    }
                    Spacer(minLength: 0)
                    Text(output.when).font(Typeface.key).monospacedDigit().foregroundStyle(.secondary)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(.tertiary)
                        .rotationEffect(.degrees(isOpen ? 90 : 0))
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if isOpen {
                if !output.arguments.isEmpty {
                    Text("Asked with").font(Typeface.key).foregroundStyle(.secondary)
                    ScriptView(script: output.arguments.pretty())
                    Text("Returned").font(Typeface.key).foregroundStyle(.secondary)
                }
                BoardBlocksView(blocks: output.blocks)
            }
        }
    }
}

// MARK: - Changes

@MainActor
final class ChangesModel: ObservableObject {
    @Published private(set) var entries: [HistoryEntry]?
    @Published private(set) var problem = ""
    @Published var days = 1

    func reload() async {
        let asked = days
        let output = await Groot.run(["history", "--days", String(asked), "--json"])
        guard asked == days else { return }
        guard output.status == 0,
              let found = try? JSONDecoder().decode([HistoryEntry].self, from: Data(output.stdout.utf8))
        else { return problem = "Couldn't load what Groot changed. \(output.error)" }
        problem = ""
        entries = found
    }
}

struct ChangesView: View {
    @ObservedObject var model: ChangesModel

    var body: some View {
        LibraryList(problem: model.problem) {
            DaysPicker(first: "Last day", days: $model.days)
            if let entries = model.entries {
                if entries.isEmpty { LibraryNote("Groot changed nothing in that time.") }
                ForEach(HistoryDay.all(in: entries)) { day in
                    LibraryHeading(title: day.name)
                    BoardSheet {
                        Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 16, verticalSpacing: 10) {
                            // By place: two of them can be alike in every word.
                            ForEach(day.entries.indices, id: \.self) { index in
                                let entry = day.entries[index]
                                GridRow {
                                    Text(entry.time).font(Typeface.detail.monospacedDigit()).foregroundStyle(.secondary)
                                    HistoryRow(entry: entry)
                                }
                            }
                        }
                    }
                }
            } else if model.problem.isEmpty {
                ProgressView().controlSize(.small)
            }
        }
        .onChange(of: model.days) { Task { await model.reload() } }
    }
}

/// The changes of one day, newest first.
struct HistoryDay: Identifiable {
    let name: String
    var entries: [HistoryEntry]

    var id: String { name }

    static func all(in entries: [HistoryEntry]) -> [HistoryDay] {
        let newest = entries.sorted { ($0.date ?? .distantPast) > ($1.date ?? .distantPast) }
        return newest.reduce(into: []) { days, entry in
            let name = entry.date.map(ISODate.day) ?? ""
            if days.last?.name == name {
                days[days.count - 1].entries.append(entry)
            } else {
                days.append(HistoryDay(name: name, entries: [entry]))
            }
        }
    }
}

private struct HistoryRow: View {
    let entry: HistoryEntry

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Text(entry.what).font(Typeface.body)
                if entry.failed == true { Tag("Failed") } else if entry.confirmed { Tag("You confirmed") }
            }
            if !entry.detail.isEmpty {
                Text(entry.detail)
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
