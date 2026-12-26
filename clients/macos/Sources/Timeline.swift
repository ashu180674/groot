// The conversation timeline in the Logs window: each question and reply with
// a plain-language summary first, failures and delays highlighted, and every
// step (model rounds, tool calls, proposals, your decisions, retries, errors)
// a click away, with its technical details a click further. The CLI
// (`groot timeline --json`) reads and words it; this only shows it.

import AppKit
import SwiftUI

/// Any JSON, kept whole so a step's details can be shown as they were stored.
indirect enum JSONTree: Decodable {
    case string(String), number(Double), bool(Bool), null
    case array([JSONTree]), object([(String, JSONTree)])

    private struct Key: CodingKey {
        let stringValue: String
        var intValue: Int? { nil }
        init(stringValue: String) { self.stringValue = stringValue }
        init?(intValue: Int) { nil }
    }

    init(from decoder: Decoder) throws {
        if let object = try? decoder.container(keyedBy: Key.self) {
            self = .object(try object.allKeys.sorted { $0.stringValue < $1.stringValue }.map {
                ($0.stringValue, try object.decode(JSONTree.self, forKey: $0))
            })
            return
        }
        if var array = try? decoder.unkeyedContainer() {
            var items: [JSONTree] = []
            while !array.isAtEnd { items.append(try array.decode(JSONTree.self)) }
            self = .array(items)
            return
        }
        let value = try decoder.singleValueContainer()
        if value.decodeNil() {
            self = .null
        } else if let bool = try? value.decode(Bool.self) {
            self = .bool(bool)
        } else if let number = try? value.decode(Double.self) {
            self = .number(number)
        } else {
            self = .string(try value.decode(String.self))
        }
    }

    var isEmpty: Bool {
        switch self {
        case .object(let fields): fields.isEmpty
        case .array(let items): items.isEmpty
        case .null: true
        default: false
        }
    }

    /// Indented, one field per line; long text keeps its own line breaks.
    func pretty(_ indent: String = "") -> String {
        switch self {
        case .string(let text): text.contains("\n") ? "\n" + text.split(separator: "\n", omittingEmptySubsequences: false).map { indent + "  " + $0 }.joined(separator: "\n") : text
        case .number(let number): number == number.rounded() && abs(number) < 1e15 ? String(Int(number)) : String(number)
        case .bool(let bool): String(bool)
        case .null: "null"
        case .array(let items):
            items.isEmpty ? "[]" : items.map { "\n\(indent)- " + $0.pretty(indent + "  ") }.joined()
        case .object(let fields):
            fields.isEmpty ? "{}" : fields.map { "\n\(indent)\($0.0): " + $0.1.pretty(indent + "  ") }.joined()
        }
    }
}

struct TimelineStep: Decodable, Identifiable {
    let id: Int
    let at: String
    let offsetMs: Int
    let kind, name, title, status: String
    let durationMs: Int?
    let failed, slow: Bool
    let detail: JSONTree

    enum CodingKeys: String, CodingKey {
        case id, at, kind, name, title, status, failed, slow, detail
        case offsetMs = "offset_ms"
        case durationMs = "duration_ms"
    }
}

struct TimelineEntry: Decodable, Identifiable {
    let id: String
    let parent: String?
    let at, client, kind, text, answer, outcome, summary: String
    let latencyMs: Int?
    let error: String?
    let problems: [String]
    let failed, slow, waiting: Bool
    let details: JSONTree
    let steps: [TimelineStep]

    enum CodingKeys: String, CodingKey {
        case id, parent, at, client, kind, text, answer, outcome, summary, error, problems
        case failed, slow, waiting, details, steps
        case latencyMs = "latency_ms"
    }

    /// "09:05:07" from the ISO time.
    var clock: String {
        guard let t = at.firstIndex(of: "T") else { return at }
        return String(at[at.index(after: t)...].prefix(8))
    }

    var day: String { String(at.prefix(10)) }
}

/// Reads the timeline through the CLI: when the window opens, when the search
/// changes, and whenever the trace file changes while it is open.
@MainActor
final class TimelineModel: ObservableObject {
    @Published private(set) var entries: [TimelineEntry] = []
    @Published private(set) var loading = false
    @Published private(set) var problem: String?
    @Published var hours: Double = 24 { didSet { refresh() } }
    @Published var search = "" { didSet { searchChanged() } }

    /// The trace database, to notice changes without asking the CLI.
    var tracePath: URL?
    private var timer: Timer?
    private var seen: Date?
    private var pending: Task<Void, Never>?
    private var reading = false

    func start() {
        refresh()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshIfChanged() }
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
    }

    private func searchChanged() {
        pending?.cancel()
        pending = Task {
            try? await Task.sleep(for: .milliseconds(300))
            if !Task.isCancelled { refresh() }
        }
    }

    /// The newest change to the trace, counting its write-ahead log.
    private func modified() -> Date? {
        guard let tracePath else { return nil }
        return [tracePath.path, tracePath.path + "-wal"].compactMap {
            (try? FileManager.default.attributesOfItem(atPath: $0))?[.modificationDate] as? Date
        }.max()
    }

    private func refreshIfChanged() {
        let now = modified()
        if now != seen { refresh() }
    }

    func refresh() {
        guard !reading else { return }
        reading = true
        loading = entries.isEmpty
        seen = modified()
        let query = search.trimmingCharacters(in: .whitespaces)
        var args = ["timeline", "--json", "--hours", String(hours), "--limit", "300"]
        if !query.isEmpty { args += ["--search", query] }
        Task {
            let output = await Groot.run(args)
            reading = false
            loading = false
            guard output.status == 0, let data = output.stdout.data(using: .utf8) else {
                problem = "Couldn't read the timeline. \(output.error)"
                return
            }
            do {
                entries = try JSONDecoder().decode([TimelineEntry].self, from: data).reversed()
                problem = nil
            } catch {
                problem = "Couldn't read the timeline: \(error.localizedDescription)"
            }
        }
    }
}

struct ConversationTimeline: View {
    @ObservedObject var model: TimelineModel
    @State private var onlyProblems = false
    @State private var open: Set<String> = []
    @State private var openSteps: Set<Int> = []

    private var shown: [TimelineEntry] {
        onlyProblems ? model.entries.filter { $0.failed || $0.slow || $0.waiting } : model.entries
    }

    var body: some View {
        let shown = shown
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                TextField("Search questions, replies, tools, errors or an id", text: $model.search)
                    .textFieldStyle(.roundedBorder)
                Picker("Since", selection: $model.hours) {
                    Text("Last hour").tag(1.0)
                    Text("Last day").tag(24.0)
                    Text("Last week").tag(168.0)
                }
                .labelsHidden()
                .fixedSize()
                Toggle("Only problems", isOn: $onlyProblems).toggleStyle(.checkbox)
            }
            .padding(.horizontal, 14)
            .padding(.bottom, 10)
            Divider()
            content(shown)
            Divider()
            HStack(spacing: 12) {
                Text(summary(shown)).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(1)
                Spacer()
                Button("Reload") { model.refresh() }.buttonStyle(.secondary)
            }
            .padding(.horizontal, 14)
            .frame(minHeight: 44)
        }
    }

    @ViewBuilder
    private func content(_ shown: [TimelineEntry]) -> some View {
        if let problem = model.problem, model.entries.isEmpty {
            ProblemLine(message: problem).padding(Metrics.gutter).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if model.loading {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if shown.isEmpty {
            Text(model.search.isEmpty ? "Nothing asked in this time." : "Nothing matches.")
                .font(Typeface.body).foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        ForEach(Array(shown.enumerated()), id: \.element.id) { index, entry in
                            if index == 0 || shown[index - 1].day != entry.day {
                                Text(entry.day).font(Typeface.detail.weight(.semibold))
                                    .foregroundStyle(.secondary).padding(.top, 4)
                            }
                            EntryCard(
                                entry: entry,
                                expanded: binding(entry),
                                openSteps: $openSteps,
                                showParent: { parent in
                                    open.insert(parent)
                                    withAnimation { proxy.scrollTo(parent, anchor: .top) }
                                }
                            )
                            .id(entry.id)
                        }
                    }
                    .padding(14)
                }
                .background(Color(nsColor: .textBackgroundColor))
            }
        }
    }

    /// Failed requests start open; anything else opens on a click.
    private func binding(_ entry: TimelineEntry) -> Binding<Bool> {
        Binding(
            get: { open.contains(entry.id) != entry.failed },
            set: { value in
                if value != entry.failed { open.insert(entry.id) } else { open.remove(entry.id) }
            })
    }

    private func summary(_ shown: [TimelineEntry]) -> String {
        let failed = shown.filter(\.failed).count
        let slow = shown.filter { $0.slow && !$0.failed }.count
        var parts = ["\(shown.count) requests"]
        if failed > 0 { parts.append("\(failed) with problems") }
        if slow > 0 { parts.append("\(slow) slow") }
        parts.append("redacted · kept on this Mac only")
        return parts.joined(separator: " · ")
    }
}

private struct EntryCard: View {
    let entry: TimelineEntry
    @Binding var expanded: Bool
    @Binding var openSteps: Set<Int>
    let showParent: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            ForEach(entry.problems, id: \.self) { problem in
                Label(problem, systemImage: problem.hasPrefix("Slow") ? "tortoise.fill" : "exclamationmark.triangle.fill")
                    .font(Typeface.detail)
                    .foregroundStyle(problem.hasPrefix("Slow") ? Palette.waiting : Palette.problem)
            }
            if !entry.text.isEmpty { bubble("You", entry.text, accent: false) }
            if !entry.answer.isEmpty { bubble("Groot", entry.answer, accent: true) }
            if let parent = entry.parent {
                Button("Said to request \(parent.prefix(8)) — show it") { showParent(parent) }
                    .buttonStyle(.link).font(Typeface.detail)
            }
            if !entry.steps.isEmpty {
                DisclosureGroup(isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(entry.steps) { step in StepRow(step: step, open: $openSteps) }
                    }
                    .padding(.top, 4)
                } label: {
                    Text("\(entry.steps.count) steps · request \(entry.id.prefix(8))")
                        .font(Typeface.detail).foregroundStyle(.secondary)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous)
                .fill(entry.failed ? Palette.problem.opacity(0.06) : Palette.wash)
        )
        .overlay(
            RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous)
                .strokeBorder(edge, lineWidth: entry.failed || entry.slow || entry.waiting ? 1 : 0)
        )
        .textSelection(.enabled)
        .contextMenu {
            Button("Copy Request ID") { copy(entry.id) }
            Button("Copy Summary") { copy("\(entry.at) \(entry.summary)\n\(entry.problems.joined(separator: "\n"))") }
        }
    }

    private var edge: Color {
        entry.failed ? Palette.problem : entry.waiting ? Palette.waiting : entry.slow ? Palette.waiting.opacity(0.6) : .clear
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: symbol).foregroundStyle(tint)
            Text(entry.clock).font(.system(size: 12, design: .monospaced)).foregroundStyle(.secondary)
            Text(entry.summary).font(Typeface.body.weight(.semibold))
            Spacer(minLength: 0)
            if entry.waiting {
                Text("Waiting for your OK").font(Typeface.key).foregroundStyle(Palette.waiting)
                    .padding(.horizontal, 7).padding(.vertical, 2)
                    .background(Capsule().fill(Palette.waiting.opacity(0.15)))
            }
        }
    }

    private var symbol: String {
        if entry.failed { return "xmark.octagon.fill" }
        if entry.outcome == "running" { return "ellipsis.circle" }
        if entry.waiting { return "hourglass" }
        if entry.slow { return "tortoise.fill" }
        return "checkmark.circle.fill"
    }

    private var tint: Color {
        entry.failed ? Palette.problem : entry.slow || entry.waiting ? Palette.waiting : Palette.accent
    }

    private func bubble(_ who: String, _ text: String, accent: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(who).font(Typeface.detail.weight(.semibold))
                .foregroundStyle(accent ? Palette.accent : .secondary)
                .frame(width: 42, alignment: .leading)
            Text(text).font(Typeface.body).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }
}

private struct StepRow: View {
    let step: TimelineStep
    @Binding var open: Set<Int>

    var body: some View {
        DisclosureGroup(isExpanded: Binding(
            get: { open.contains(step.id) },
            set: { if $0 { open.insert(step.id) } else { open.remove(step.id) } })
        ) {
            Text(technical)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(8)
                .background(RoundedRectangle(cornerRadius: Metrics.fieldRadius).fill(Palette.wash))
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(String(format: "+%.2fs", Double(step.offsetMs) / 1000))
                    .font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                    .frame(width: 64, alignment: .leading)
                Image(systemName: symbol).foregroundStyle(tint).frame(width: 16)
                Text(step.title).font(Typeface.detail).foregroundStyle(step.failed ? Palette.problem : .primary)
                    .lineLimit(2)
                Spacer(minLength: 8)
                if let duration = step.durationMs {
                    Text(duration >= 1000 ? String(format: "%.1f s", Double(duration) / 1000) : "\(duration) ms")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(step.slow ? Palette.waiting : .secondary)
                        .fontWeight(step.slow ? .semibold : .regular)
                }
            }
        }
    }

    private var technical: String {
        var lines = [
            "kind: \(step.kind)", "name: \(step.name)", "status: \(step.status)", "at: \(step.at)",
        ]
        if let duration = step.durationMs { lines.append("duration: \(duration) ms") }
        if !step.detail.isEmpty { lines.append("detail:" + step.detail.pretty("  ")) }
        return lines.joined(separator: "\n")
    }

    private var symbol: String {
        switch step.kind {
        case "model": "sparkles"
        case "tool": step.status == "proposed" ? "hand.raised.fill" : "wrench.and.screwdriver.fill"
        case "action": "checkmark.seal.fill"
        case "steer", "answered": "arrow.triangle.turn.up.right.diamond.fill"
        case "asked": "person.fill.questionmark"
        case "queued": "text.line.last.and.arrowtriangle.forward"
        case "screen": "macwindow"
        case "conversation": "bubble.left.and.bubble.right"
        case "fill": "character.cursor.ibeam"
        case "retry": "arrow.clockwise"
        default: "exclamationmark.bubble"
        }
    }

    private var tint: Color {
        step.failed ? Palette.problem : step.slow || step.status == "proposed" ? Palette.waiting : Palette.accent
    }
}
