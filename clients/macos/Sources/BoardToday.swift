// The board's Today: your to-dos, the reminders still to come, and what Groot is doing.
// You tick, cancel and stop here; adding is a matter of telling Groot.
import SwiftUI

@MainActor
final class TodayModel: ObservableObject {
    /// The same list the panel shows (⌥⇧T).
    let todos: TodoModel
    let reminders = ReminderModel()
    let tasks = TaskModel()

    init(todos: TodoModel) { self.todos = todos }

    func reload() async {
        async let todos: Void = todos.refresh()
        async let reminders: Void = reminders.refresh()
        async let tasks: Void = tasks.refresh()
        _ = await (todos, reminders, tasks)
    }
}

struct TodayView: View {
    let model: TodayModel

    var body: some View {
        LibraryList {
            TodosPart(model: model.todos)
            RemindersPart(model: model.reminders)
            TasksPart(model: model.tasks)
        }
    }
}

private struct TodosPart: View {
    @ObservedObject var model: TodoModel

    var body: some View {
        LibraryHeading(title: "To-dos", count: model.open)
        if let problem = model.problem { LibraryProblem(problem) }
        if !model.todos.isEmpty {
            TodoRows(model: model).padding(6).onSheet()
        } else if !model.loading, model.problem == nil {
            LibraryRows { LibraryNote(TodoRows.none) }
        }
    }
}

private struct RemindersPart: View {
    @ObservedObject var model: ReminderModel

    var body: some View {
        LibraryHeading(title: "Reminders", count: model.coming)
        if let problem = model.problem { LibraryProblem(problem) }
        if !model.reminders.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(model.reminders) { reminder in
                    ReminderRow(
                        reminder: reminder, leaving: model.leaving.contains(reminder.id),
                        cancel: { model.cancel(reminder) }, undo: { model.undo(reminder.id) })
                }
            }
            .padding(6)
            .onSheet()
        } else if !model.loading, model.problem == nil {
            LibraryRows { LibraryNote("None to come. Say “Remind me to call the bank tomorrow at 5”.") }
        }
    }
}

private struct TasksPart: View {
    @ObservedObject var model: TaskModel

    var body: some View {
        LibraryHeading(title: "Tasks", count: model.open)
        if let problem = model.problem { LibraryProblem(problem) }
        TaskRows(model: model)
    }
}
