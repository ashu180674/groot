// The tasks, on the board under Today: what is queued or running, then the latest
// finished, each with its corrections and progress notes, and the context Groot
// saved for later tasks. It shows what `groot tasks` lists: a running task is
// changed by talking to it (control.md), and one that goes on in the background can
// also be stopped here.

import SwiftUI

struct GrootTask: Decodable, Identifiable {
    struct Note: Decodable {
        let kind, text: String
    }

    /// One part of a long task's plan, and what it turned up.
    struct Part: Decodable {
        let part: Int
        let text, status, found: String

        var symbol: String {
            switch status {
            case "done": "checkmark.circle.fill"
            case "blocked": "exclamationmark.circle"
            default: "circle"
            }
        }

        var standing: String {
            switch status {
            case "done": "Done"
            case "blocked": "Blocked"
            default: "To do"
            }
        }
    }

    let id, title, status, updated: String
    let notes: [Note]
    let plan: [Part]

    var isOpen: Bool { ["queued", "active", "paused", "background"].contains(status) }
    var isInBackground: Bool { status == "background" }

    /// Where it stands, in words.
    var standing: String {
        switch status {
        case "queued": "Queued"
        case "active": "Running"
        case "paused": "Paused"
        case "background": "In the background"
        case "done": "Done"
        case "failed": "Failed"
        case "stopped": "You stopped it"
        case "interrupted": "Unfinished"
        default: status
        }
    }

    var symbol: String {
        switch status {
        case "queued": "clock"
        case "active": "play.circle.fill"
        case "paused": "pause.circle.fill"
        case "background": "arrow.triangle.2.circlepath"
        case "done": "checkmark.circle.fill"
        case "stopped": "stop.circle"
        default: "exclamationmark.circle.fill"
        }
    }
}

private struct TaskBoard: Decodable {
    struct Context: Decodable, Identifiable {
        let id, text: String
    }

    let tasks: [GrootTask]
    let context: [Context]
}

@MainActor
final class TaskModel: ObservableObject {
    @Published fileprivate var board: TaskBoard?
    @Published private(set) var problem: String?

    /// What isn't over yet: the heading's count.
    var open: Int { board?.tasks.count(where: \.isOpen) ?? 0 }

    func refresh() async {
        let output = await Groot.run(["tasks", "--json"])
        guard output.status == 0,
            let board = try? JSONDecoder().decode(TaskBoard.self, from: Data(output.stdout.utf8))
        else {
            problem = "Couldn't load your tasks. \(output.error)"
            return
        }
        problem = nil
        self.board = board
    }

    /// Stops one that goes on in the background.
    func stop(_ task: GrootTask) async {
        // It may just have ended by itself: the list says so.
        _ = await Groot.run(["tasks", "stop", task.id])
        await refresh()
    }
}

struct TaskRows: View {
    @ObservedObject var model: TaskModel
    /// What is over is one click away: most of it is questions that were answered.
    @State private var showsFinished = false

    var body: some View {
        if let board = model.board {
            let running = board.tasks.filter(\.isOpen)
            let finished = board.tasks.filter { !$0.isOpen }
            BoardSheet {
                if running.isEmpty {
                    Text("Nothing going on. What you ask Groot to do shows up here.").font(Typeface.detail).foregroundStyle(.secondary)
                }
                ForEach(running, content: row)
                if !finished.isEmpty {
                    Button { showsFinished.toggle() } label: {
                        Label("\(finished.count) finished lately", systemImage: showsFinished ? "chevron.down" : "chevron.right")
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    if showsFinished { ForEach(finished, content: row) }
                }
                if !board.context.isEmpty {
                    Text("Saved for later tasks").font(Typeface.key).foregroundStyle(.secondary)
                    ForEach(board.context) { note in
                        Text(note.text)
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
        }
    }

    private func row(_ task: GrootTask) -> some View {
        TaskRow(task: task) { Task { await model.stop(task) } }
    }
}

private struct TaskRow: View {
    let task: GrootTask
    let stop: () -> Void

    private var tint: Color {
        if ["failed", "interrupted"].contains(task.status) { return Palette.problem }
        return task.isOpen ? Palette.accent : .secondary
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: task.symbol).font(.system(size: 13)).foregroundStyle(tint)
            VStack(alignment: .leading, spacing: 3) {
                Text(task.title)
                    .font(Typeface.body)
                    .foregroundStyle(task.isOpen ? Color.primary : Color.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Text("\(Text(task.standing).foregroundStyle(tint)) · \(task.updated)")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                ForEach(task.plan, id: \.part) { PartRow(part: $0) }
                ForEach(task.notes.indices, id: \.self) { index in
                    let note = task.notes[index]
                    Text(note.kind == "correction" ? "You: \(note.text)" : note.text)
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 12)
            if task.isInBackground {
                Button("Stop", action: stop).buttonStyle(.secondary)
            }
        }
        .accessibilityElement(children: task.isInBackground ? .contain : .combine)
    }
}

private struct PartRow: View {
    let part: GrootTask.Part

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: part.symbol)
                .font(Typeface.detail)
                .foregroundStyle(part.status == "blocked" ? Palette.problem : .secondary)
                .accessibilityLabel(part.standing)
            VStack(alignment: .leading, spacing: 1) {
                Text(part.text).font(Typeface.detail)
                if !part.found.isEmpty {
                    Text(part.found).font(Typeface.detail).foregroundStyle(.secondary)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }
}
