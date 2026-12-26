// Settings → Memory: what Groot has learned about you, to read, add to and
// forget. It reads and changes memory only through `groot memory`, and what you
// type travels on stdin. Only your own words get in this way: nothing read from
// mail, calendar or the screen.
import AppKit
import SwiftUI

struct Fact: Decodable, Identifiable {
    let id: String
    let fact: String
    /// The day it was saved, and "asked" or "learned". An older fact may have neither.
    let since: String?
    let how: String?

    /// How and since when Groot knows it, or nil when it doesn't say.
    var origin: String? {
        let source = switch how {
        case "asked": "You asked Groot to remember this"
        case "learned": "Picked up from something you said"
        default: "Saved"
        }
        guard let since, let day = try? Date(since, strategy: .iso8601.year().month().day()) else { return nil }
        return "\(source), \(day.formatted(.dateTime.day().month(.abbreviated).year()))"
    }
}

private struct MemoryListing: Decodable {
    let facts: [Fact]
    /// profile.md, when the service runs on this Mac.
    let profile: String?
}

@MainActor
final class MemoryModel: ObservableObject {
    @Published var facts: [Fact] = []
    @Published var profile: String?
    @Published var loaded = false
    @Published var busy = false
    @Published var message = ""
    @Published var failed = false
    /// Forgotten, waiting out the seconds Undo has before it is gone.
    @Published var forgetting: Set<String> = []
    private var waiting: [String: Task<Void, Never>] = [:]
    private static let undoSeconds = 4.0

    func reload() async {
        if !loaded { failed = false }
        let output = await Groot.run(["memory", "--json"])
        guard output.status == 0,
              let listing = try? JSONDecoder().decode(MemoryListing.self, from: Data(output.stdout.utf8))
        else { return fail("Couldn't load what Groot remembers. \(output.error)") }
        facts = listing.facts
        profile = listing.profile
        loaded = true
    }

    /// Saves a fact in the user's own words; false if it was refused.
    func remember(_ fact: String) async -> Bool {
        busy = true
        failed = false
        message = "Remembering…"
        defer { busy = false }
        let output = await Groot.run(["memory", "add"], input: fact)
        guard output.status == 0 else {
            fail(output.error)
            return false
        }
        message = output.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        await reload()
        return true
    }

    func forget(_ fact: Fact) {
        forgetting.insert(fact.id)
        waiting[fact.id] = Task { [weak self] in
            try? await Task.sleep(for: .seconds(Self.undoSeconds))
            guard !Task.isCancelled else { return }
            await self?.forgetNow(fact)
        }
    }

    func undo(_ fact: Fact) {
        waiting.removeValue(forKey: fact.id)?.cancel()
        forgetting.remove(fact.id)
    }

    private func forgetNow(_ fact: Fact) async {
        waiting[fact.id] = nil
        facts.removeAll { $0.id == fact.id }
        forgetting.remove(fact.id)
        let output = await Groot.run(["memory", "forget", fact.id])
        if output.status != 0 { fail(output.error) } else { message = "Forgotten." }
        await reload()
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

struct MemoryPane: View {
    static let title = "Memory"
    static let about = "What Groot knows about you, in your own words."

    @ObservedObject var model: MemoryModel
    @State private var draft = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Card {
                HStack(spacing: 10) {
                    TextField("Something Groot should always know, like “Ariel is my manager”", text: $draft)
                        .grootField()
                        .onSubmit(add)
                    Button("Remember", action: add)
                        .buttonStyle(.primary)
                        .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty || model.busy)
                }
                .padding(14)
            }
            VStack(alignment: .leading, spacing: 8) {
                Text(!model.loaded ? "Facts learned"
                     : model.facts.count == 1 ? "1 fact learned" : "\(model.facts.count) facts learned")
                    .font(Typeface.key)
                    .foregroundStyle(.secondary)
                    .padding(.leading, 4)
                Card {
                    if !model.loaded && model.failed {
                        HStack {
                            Text("Groot's service didn't answer.")
                                .font(Typeface.detail)
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button("Try Again") { Task { await model.reload() } }
                                .buttonStyle(.secondary)
                        }
                        .padding(14)
                    } else if !model.loaded {
                        ProgressView().controlSize(.small).padding(14)
                    } else if model.facts.isEmpty {
                        Text("Nothing yet. Tell Groot something about yourself, here or when you ask it something.")
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .padding(14)
                    } else {
                        ForEach(model.facts) { fact in
                            if fact.id != model.facts.first?.id { Divider().padding(.leading, 14) }
                            FactRow(
                                fact: fact, forgetting: model.forgetting.contains(fact.id),
                                forget: { model.forget(fact) }, undo: { model.undo(fact) })
                        }
                    }
                }
            }
            if let profile = model.profile {
                HStack(spacing: 10) {
                    Label("Groot also reads what you wrote yourself in profile.md.", systemImage: "doc.text")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Open profile.md") {
                        NSWorkspace.shared.open(URL(fileURLWithPath: profile))
                    }
                    .buttonStyle(.secondary)
                }
                .padding(.horizontal, 4)
            }
        }
        .task { await model.reload() }
    }

    private func add() {
        let fact = draft.trimmingCharacters(in: .whitespaces)
        guard !fact.isEmpty, !model.busy else { return }
        Task { if await model.remember(fact) { draft = "" } }
    }
}

private struct FactRow: View {
    let fact: Fact
    let forgetting: Bool
    let forget: () -> Void
    let undo: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(fact.fact)
                    .font(Typeface.body)
                    .strikethrough(forgetting)
                    .foregroundStyle(forgetting ? Color.secondary : Color.primary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                if let origin = fact.origin {
                    Text(origin)
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if forgetting {
                Button("Undo", action: undo)
                    .buttonStyle(.plain)
                    .font(Typeface.button)
                    .foregroundStyle(Palette.accent)
            } else {
                IconButton(symbol: "trash", help: "Forget this", action: forget)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }
}
