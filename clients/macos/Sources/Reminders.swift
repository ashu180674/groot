// The reminders still to come, on the board under Today: what each says, when it is
// due and how it repeats, with a way to cancel it. It reads and changes them only
// through `groot reminders`; setting one is a matter of asking Groot.
import SwiftUI

struct Reminder: Decodable, Identifiable {
    let id, text, at: String
    /// "every weekday at 11:00", and the last day it does so.
    let repeats, until: String?

    /// "Every weekday at 11:00, until 30 Jan 2026".
    var rhythm: String? {
        guard let repeats else { return nil }
        let words = repeats.prefix(1).uppercased() + repeats.dropFirst()
        guard let until, let day = try? Date(until, strategy: .iso8601.year().month().day()) else { return words }
        return "\(words), until \(day.formatted(.dateTime.day().month(.abbreviated).year()))"
    }
}

@MainActor
final class ReminderModel: UndoableModel {
    @Published private(set) var reminders: [Reminder] = []
    @Published private(set) var problem: String?
    @Published private(set) var loading = true

    /// What will still come: the heading's count.
    var coming: Int { reminders.count { !leaving.contains($0.id) } }

    func refresh() async {
        let output = await Groot.run(["reminders", "--json"])
        loading = false
        guard output.status == 0,
              let listed = try? JSONDecoder().decode([Reminder].self, from: Data(output.stdout.utf8))
        else { return problem = "Couldn't load your reminders. \(output.error)" }
        problem = nil
        reminders = listed
    }

    func cancel(_ reminder: Reminder) {
        takeOff(reminder.id) { [weak self] in
            self?.reminders.removeAll { $0.id == reminder.id }
            // It may just have been delivered: the list says so.
            _ = await Groot.run(["reminders", "cancel", reminder.id])
            await self?.refresh()
        }
    }
}

struct ReminderRow: View {
    let reminder: Reminder
    let leaving: Bool
    let cancel: () -> Void
    let undo: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: reminder.repeats == nil ? "bell" : "repeat")
                .font(.system(size: 13))
                .foregroundStyle(leaving ? Color.secondary : Palette.accent)
                .frame(width: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text(reminder.text)
                    .font(Typeface.body)
                    .strikethrough(leaving)
                    .foregroundStyle(leaving ? Color.secondary : Color.primary)
                if let rhythm = reminder.rhythm {
                    Text(rhythm).font(Typeface.detail).foregroundStyle(.secondary)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 12)
            if leaving {
                UndoButton(action: undo)
            } else {
                Text(ListedMoment.words(reminder.at)).font(Typeface.detail).foregroundStyle(.secondary)
                IconButton(
                    symbol: "xmark", help: reminder.repeats == nil ? "Cancel this reminder" : "Cancel it and all its repeats",
                    action: cancel)
            }
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 8)
    }
}
