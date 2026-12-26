// The to-do list, in the Groot panel (⌥⇧T) and on the board under Today: open to-dos,
// each with a circle to tick it off. A ticked to-do waits a few seconds, struck
// through, so Undo can take it back. It reads and changes the list only through
// `groot todos` and `groot todo-done`.

import SwiftUI

struct Todo: Decodable, Identifiable {
    let id: String
    let text: String
    let due: String?
    let overdue: Bool

    var when: String? { due.map(ListedMoment.words) }
}

@MainActor
final class TodoModel: UndoableModel {
    @Published var todos: [Todo] = []
    @Published var problem: String?
    /// Nothing has loaded yet.
    @Published var loading = true

    func refresh() async {
        let output = await Groot.run(["todos", "--json"])
        loading = false
        guard output.status == 0, let data = output.stdout.data(using: .utf8),
            let todos = try? JSONDecoder().decode([Todo].self, from: data)
        else {
            problem = "Couldn't load your list. \(output.error)"
            return
        }
        problem = nil
        self.todos = todos
    }

    /// What is still to do: the header's count.
    var open: Int { todos.count { !leaving.contains($0.id) } }

    func done(_ todo: Todo) {
        takeOff(todo.id) { [weak self] in
            self?.todos.removeAll { $0.id == todo.id }
            let output = await Groot.run(["todo-done", todo.id])
            await self?.refresh()
            if output.status != 0 { self?.problem = output.error }
        }
    }
}

/// The panel's title while the list shows: "To-dos · 3".
struct TodoTitle: View {
    @ObservedObject var model: TodoModel

    var body: some View {
        Text(model.open == 0 ? "To-dos" : "To-dos · \(model.open)")
    }
}

struct TodoList: View {
    @ObservedObject var model: TodoModel

    var body: some View {
        if let problem = model.problem {
            ProblemLine(message: problem)
        } else if model.loading {
            ProgressView().controlSize(.small)
        } else if model.todos.isEmpty {
            Text(TodoRows.none)
                .font(Typeface.body)
                .foregroundStyle(.secondary)
        } else {
            FittedScroll { TodoRows(model: model) }
        }
    }
}

struct TodoRows: View {
    @ObservedObject var model: TodoModel
    static let none = "Nothing on your list. Tell Groot what you'll do, and it goes here."

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(model.todos) { todo in
                TodoRow(
                    todo: todo, ticked: model.leaving.contains(todo.id),
                    done: { model.done(todo) }, undo: { model.undo(todo.id) })
            }
        }
    }
}

private struct TodoRow: View {
    let todo: Todo
    let ticked: Bool
    let done: () -> Void
    let undo: () -> Void
    @State private var hovering = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Button(action: ticked ? undo : done) {
                Image(systemName: ticked ? "checkmark.circle.fill" : hovering ? "checkmark.circle" : "circle")
                    .font(.system(size: 15))
                    .foregroundStyle(ticked || hovering ? Palette.accent : Color.secondary)
            }
            .buttonStyle(.plain)
            .help(ticked ? "Not done after all" : "Mark done")
            Text(todo.text)
                .font(Typeface.body)
                .strikethrough(ticked)
                .foregroundStyle(ticked ? Color.secondary : Color.primary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 12)
            if ticked {
                UndoButton(action: undo)
            } else if let when = todo.when {
                HStack(spacing: 4) {
                    if todo.overdue { Image(systemName: "exclamationmark.circle.fill") }
                    Text(when)
                }
                .font(Typeface.detail)
                .foregroundStyle(todo.overdue ? Palette.problem : Color.secondary)
                .help(todo.overdue ? "Overdue" : "Due")
            }
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 8)
        .background(
            RoundedRectangle(cornerRadius: Metrics.fieldRadius, style: .continuous).fill(hovering ? Palette.wash : Color.clear)
        )
        .onHover { hovering = $0 }
    }
}
