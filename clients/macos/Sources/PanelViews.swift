// How the Groot panel (Panel.swift) looks in each mode. Every mode has the same
// header (the live seedling, then the question field or a title) and, below a
// hairline, the same gutter; buttons sit at the bottom right, the one to do
// next filled in Groot's green.

import SwiftUI

struct PanelView: View {
    @ObservedObject var model: PanelModel
    @FocusState private var fieldFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            content
        }
        .frame(width: Metrics.panelWidth, alignment: .topLeading)
        .fixedSize(horizontal: false, vertical: true)
        .overlay(
            RoundedRectangle(cornerRadius: Metrics.panelRadius, style: .continuous)
                .strokeBorder(Palette.edge, lineWidth: 1)
        )
        .tint(Palette.accent)
        .onExitCommand { model.cancel() }
        .onChange(of: model.focusRequest) { fieldFocused = true }
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 12) {
            SeedlingView(model: model.seedling, size: Metrics.seedlingInHeader)
            if model.mode.hasField {
                field
            } else if case .todos = model.mode {
                TodoTitle(model: model.todos)
                    .font(Typeface.title)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text(title)
                    .font(Typeface.title)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            trailing
        }
        .padding(.leading, 12)
        .padding(.trailing, Metrics.gutter)
        .frame(height: Metrics.headerHeight)
    }

    private var field: some View {
        TextField(placeholder, text: $model.draft)
            .textFieldStyle(.plain)
            .font(Typeface.field)
            .focused($fieldFocused)
            .disabled(model.mode.isThinking)
            .onSubmit(submit)
    }

    private var placeholder: String {
        if case .answer = model.mode { return "Ask a follow-up" }
        return "Ask Groot"
    }

    private func submit() {
        let question = model.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty, !model.mode.isThinking else { return }
        model.actions.ask(question, model.includeWindow && model.frontApp != nil)
    }

    private var title: String {
        switch model.mode {
        case .review: "Review before it runs"
        case .result(let title, _, _): title
        case .confirm: "Should Groot do this?"
        case .countdown: "Groot is about to do this"
        case .tasks: "Tasks"
        case .history: "Changes in the last day"
        default: ""
        }
    }

    @ViewBuilder
    private var trailing: some View {
        switch model.mode {
        case .ask: EmptyView()
        case .thinking: KeyHint(key: "esc", does: "stop")
        case .confirm, .countdown: EmptyView()
        default: IconButton(symbol: "xmark", help: "Close") { model.actions.close() }
        }
    }

    // MARK: Body

    @ViewBuilder
    private var content: some View {
        switch model.mode {
        case .ask:
            AskFooter(model: model)
        case .thinking:
            EmptyView()
        case .answer(let answer):
            Gutter { AnswerBody(answer: answer, review: model.actions.review) }
        case .problem(let message):
            Gutter { ProblemLine(message: message) }
        case .review(let proposal):
            Gutter { ReviewBody(proposal: proposal, actions: model.actions) }
        case .result(_, let text, let failed):
            Gutter {
                if failed {
                    ProblemLine(message: text)
                } else {
                    Text(text).font(Typeface.body).textSelection(.enabled)
                }
            }
        case .confirm(let what, let spoken):
            Gutter { ConfirmBody(what: what, spoken: spoken, answer: model.confirm) }
        case .countdown(let what, let deadline):
            Gutter { CountdownBody(what: what, deadline: deadline, answer: model.confirm) }
        case .todos:
            Gutter { TodoList(model: model.todos) }
        case .tasks:
            Gutter { TaskList(model: model.tasks) }
        case .history(let entries):
            Gutter { HistoryList(entries: entries) }
        }
    }
}

/// Below the header: a hairline, then the gutter.
private struct Gutter<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        Divider().opacity(0.6)
        VStack(alignment: .leading, spacing: 14) { content }
            .padding(Metrics.gutter)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A body that grows with what it holds, then scrolls past `Metrics.bodyMaxHeight`.
struct FittedScroll<Content: View>: View {
    @ViewBuilder let content: Content
    @State private var height: CGFloat = 1

    var body: some View {
        ScrollView {
            content
                .frame(maxWidth: .infinity, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
        }
        .scrollBounceBehavior(.basedOnSize)
        .frame(height: min(max(height, 1), Metrics.bodyMaxHeight))
    }
}

/// A row of buttons at the bottom right.
private struct Buttons<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        HStack(spacing: 8) {
            Spacer()
            content
        }
        .padding(.top, 4)
    }
}

// MARK: - Asking

private struct AskFooter: View {
    @ObservedObject var model: PanelModel

    var body: some View {
        HStack(spacing: 14) {
            if let app = model.frontApp {
                Toggle(isOn: $model.includeWindow) {
                    Text("Include the \(app) window").font(Typeface.detail)
                }
                .toggleStyle(.checkbox)
                .help("Groot reads that window only if you tick this.")
            }
            Spacer()
            KeyHint(key: "return", does: "ask")
            KeyHint(key: "esc", does: "close")
        }
        .padding(.horizontal, Metrics.gutter)
        .padding(.bottom, 14)
    }
}

private struct AnswerBody: View {
    let answer: Answer
    let review: (Proposal) -> Void

    var body: some View {
        Text(answer.question)
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .lineLimit(2)
        FittedScroll {
            Text(answer.text)
                .font(Typeface.body)
                .lineSpacing(3)
                .textSelection(.enabled)
        }
        if let note = answer.note {
            Text(note).font(Typeface.detail).foregroundStyle(.secondary)
        }
        if let first = answer.waiting.first {
            WaitingRow(count: answer.waiting.count) { review(first) }
        }
    }
}

/// Writes the answer proposed: nothing has run until the user reviews them.
private struct WaitingRow: View {
    let count: Int
    let review: () -> Void

    var body: some View {
        HStack(spacing: 10) {
            Circle().fill(Palette.waiting).frame(width: 8, height: 8)
            Text(count == 1 ? "1 change is waiting for your OK. Nothing has run." :
                    "\(count) changes are waiting for your OK. Nothing has run.")
                .font(Typeface.detail)
            Spacer()
            Button("Review", action: review).buttonStyle(.secondary)
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.waiting.opacity(0.12)))
    }
}

struct ProblemLine: View {
    let message: String

    var body: some View {
        Label {
            Text(message).font(Typeface.body).textSelection(.enabled)
        } icon: {
            Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Palette.problem)
        }
    }
}

// MARK: - Reviewing and confirming

private struct ReviewBody: View {
    let proposal: Proposal
    let actions: PanelActions
    @State private var showsScript = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(proposal.title).font(Typeface.lead)
            Text(proposal.consequence).font(Typeface.detail).foregroundStyle(.secondary)
            if proposal.tainted == true {
                Text("Groot had read other people's text before this: check it is what you want.")
                    .font(Typeface.detail)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let warning = proposal.warning {
                Label(warning, systemImage: "exclamationmark.triangle")
                    .font(Typeface.detail)
                    .foregroundStyle(Palette.waiting)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        // Every argument, in full: what runs is exactly what is shown.
        FittedScroll {
            Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 16, verticalSpacing: 8) {
                ForEach(proposal.rows, id: \.name) { row in
                    GridRow {
                        Text(row.name)
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .gridColumnAlignment(.trailing)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(row.readable ?? row.value)
                                .font(Typeface.body)
                            // A date in words, with the value that runs right under it.
                            if row.readable != nil {
                                Text(row.value)
                                    .font(Typeface.detail.monospaced())
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.wash))
        if let script = proposal.script {
            DisclosureGroup(isExpanded: $showsScript) {
                ScriptView(script: script).padding(.top, 6)
            } label: {
                Text("Script (\(script.split(separator: "\n", omittingEmptySubsequences: false).count) lines)")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .contentShape(Rectangle())
                    .onTapGesture { showsScript.toggle() }
            }
            // Open at once when it could take something of yours to a website.
            .onAppear { showsScript = proposal.warning != nil }
        }
        Buttons {
            Button("Later") { actions.close() }.buttonStyle(.secondary)
            Button("Reject") { actions.decide(proposal, false) }.buttonStyle(.secondary)
            // No keyboard shortcut: a write runs only on a deliberate click.
            Button("Run") { actions.decide(proposal, true) }.buttonStyle(.primary)
        }
    }
}

private struct ConfirmBody: View {
    let what: String
    let spoken: Bool
    let answer: (Bool) -> Void

    var body: some View {
        Text(what.prefix(1).uppercased() + what.dropFirst())
            .font(Typeface.lead)
            .fixedSize(horizontal: false, vertical: true)
        Text(spoken ? "Say yes or no, say what to change, or click." : "For the task in the background. Click to answer.")
            .font(Typeface.detail).foregroundStyle(.secondary)
        Buttons {
            Button("Stop") { answer(false) }.buttonStyle(.secondary)
            // No keyboard shortcut: a stray Return must never say yes.
            Button("Do it") { answer(true) }.buttonStyle(.primary)
        }
    }
}

private struct CountdownBody: View {
    let what: String
    let deadline: Date
    let answer: (Bool) -> Void

    var body: some View {
        Text(what.prefix(1).uppercased() + what.dropFirst())
            .font(Typeface.lead)
            .fixedSize(horizontal: false, vertical: true)
        TimelineView(.periodic(from: .now, by: 0.5)) { context in
            Text(ReviewCountdown.text(remaining: deadline.timeIntervalSince(context.date)))
                .font(Typeface.detail).foregroundStyle(.secondary)
        }
        Buttons {
            Button("Stop") { answer(false) }.buttonStyle(.secondary)
            // No keyboard shortcut: a stray Return must never cut the review short.
            Button("Do it now") { answer(true) }.buttonStyle(.primary)
        }
    }
}

/// What a timed review card says while it counts down.
enum ReviewCountdown {
    static func text(remaining: TimeInterval) -> String {
        let seconds = max(0, Int(remaining.rounded(.up)))
        return seconds == 0 ? "Doing it now." : "Doing this in \(seconds) s. Say stop, press Esc or click Stop to cancel."
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let checks = [
            ("counts whole seconds up", text(remaining: 4.2).hasPrefix("Doing this in 5 s.")),
            ("never below zero", text(remaining: -1) == "Doing it now."),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") review: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}

// MARK: - History

private struct HistoryList: View {
    let entries: [HistoryEntry]?

    /// Newest first, under a heading for each day.
    private var days: [(day: String, entries: [HistoryEntry])] {
        let newest = (entries ?? []).sorted { ($0.date ?? .distantPast) > ($1.date ?? .distantPast) }
        return newest.reduce(into: []) { days, entry in
            let day = entry.date.map(ISODate.day) ?? ""
            if days.last?.day == day {
                days[days.count - 1].entries.append(entry)
            } else {
                days.append((day, [entry]))
            }
        }
    }

    var body: some View {
        if let entries {
            if entries.isEmpty {
                Text("Groot changed nothing in the last day.").font(Typeface.body).foregroundStyle(.secondary)
            } else {
                FittedScroll {
                    VStack(alignment: .leading, spacing: 16) {
                        ForEach(days, id: \.day) { day in
                            VStack(alignment: .leading, spacing: 8) {
                                Text(day.day)
                                    .font(Typeface.key)
                                    .foregroundStyle(.secondary)
                                Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 16, verticalSpacing: 10) {
                                    ForEach(day.entries) { entry in
                                        GridRow {
                                            Text(entry.time)
                                                .font(Typeface.detail.monospacedDigit())
                                                .foregroundStyle(.secondary)
                                            HistoryRow(entry: entry)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } else {
            ProgressView().controlSize(.small)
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
    }
}
