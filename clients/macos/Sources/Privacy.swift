// Settings → Privacy: what Groot keeps about you, for how long, and deleting it.
// It reads and deletes only through `groot privacy`: counts and dates, never
// what was said. Every deletion says what goes and asks first.
import SwiftUI

struct Kept: Decodable, Identifiable {
    let id, title, what, `where`, kept_for: String
    let count: Int?
    /// The day of the oldest one, as 2026-12-24.
    let oldest: String?
    /// What deleting it all does; empty when it can't be deleted here.
    let deleting: String

    /// "214, the oldest from 24 Dec 2026".
    var amount: String? {
        guard let count else { return nil }
        guard count > 0 else { return "None" }
        guard let oldest, let day = try? Date(oldest, strategy: .iso8601.year().month().day()) else {
            return count.formatted()
        }
        return "\(count.formatted()), the oldest from \(day.formatted(.dateTime.day().month(.abbreviated).year()))"
    }
}

@MainActor
final class PrivacyModel: ObservableObject {
    @Published var kept: [Kept] = []
    @Published var loaded = false
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false

    func reload() async {
        let output = await Groot.run(["privacy", "--json"])
        guard output.status == 0,
              let listing = try? JSONDecoder().decode([Kept].self, from: Data(output.stdout.utf8))
        else { return fail("Couldn't load what Groot keeps. \(output.error)") }
        failed = false
        kept = listing
        loaded = true
    }

    func delete(_ entry: Kept) {
        busy = true
        failed = false
        message = "Deleting…"
        Task {
            defer { busy = false }
            let output = await Groot.run(["privacy", "delete", entry.id, "--yes"])
            guard output.status == 0 else { return fail("Not deleted. \(output.error)") }
            await reload()
            if !failed { message = "\(entry.title) deleted." }
        }
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

struct PrivacyPane: View {
    static let title = "Privacy"
    static let about = "What Groot keeps about you, for how long, and deleting it."

    @ObservedObject var model: PrivacyModel
    /// Opens the board where one kind is looked through and taken away one by one.
    let openBoard: (BoardPlace) -> Void
    @State private var deleting: Kept?

    private static let places: [String: BoardPlace] = [
        "memory": .aboutYou, "todos": .today, "reminders": .today, "made_tools": .tools, "workspace": .notebook,
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            CardTitle("What is kept now")
            Card {
                if model.loaded {
                    ForEach(model.kept) { entry in
                        if entry.id != model.kept.first?.id { Divider().padding(.leading, 14) }
                        row(entry)
                    }
                } else if model.failed {
                    HStack {
                        Text("Groot's service didn't answer.").font(Typeface.detail).foregroundStyle(.secondary)
                        Spacer()
                        Button("Try Again") { Task { await model.reload() } }.buttonStyle(.secondary)
                    }
                    .padding(14)
                } else {
                    ProgressView().controlSize(.small).padding(14)
                }
            }
            Label(
                "Never kept: pictures of your screen, and what Groot typed into a field for you.",
                systemImage: "eye.slash"
            )
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .padding(4)
        }
        .task { await model.reload() }
        .alert(
            "Delete \(deleting?.title.lowercased() ?? "")?",
            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
            presenting: deleting
        ) { entry in
            Button("Delete", role: .destructive) { model.delete(entry) }
            Button("Cancel", role: .cancel) {}
        } message: { entry in
            Text("\(entry.deleting) This can't be undone.")
        }
    }

    private func row(_ entry: Kept) -> some View {
        HStack(alignment: .center, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text(entry.title).font(Typeface.body)
                Text(entry.what)
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let amount = entry.amount { fact("Now", amount) }
                fact("Kept", entry.kept_for)
                fact("Where", (entry.where as NSString).abbreviatingWithTildeInPath)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let place = Self.places[entry.id] {
                Button("Show on the Board") { openBoard(place) }
                    .buttonStyle(.secondary)
                    .accessibilityLabel("Show \(entry.title) on the board")
            } else if !entry.deleting.isEmpty {
                Button("Delete…") { deleting = entry }
                    .buttonStyle(.secondary)
                    .disabled(model.busy)
                    .accessibilityLabel("Delete \(entry.title)")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
    }

    private func fact(_ name: String, _ text: String) -> some View {
        Text("\(Text(name).fontWeight(.semibold))  \(text)")
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }
}
