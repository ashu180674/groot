// "About you", in the board's Notebook: what Groot has learned about you, to read,
// add to and forget. It reads and changes memory only through `groot memory`, and
// what you type travels on stdin. Only your own words get in this way: nothing read from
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
final class MemoryModel: UndoableModel, ReportingModel {
    @Published private(set) var facts: [Fact] = []
    @Published private(set) var profile: String?
    @Published private(set) var loaded = false
    @Published private(set) var busy = false
    @Published var message = ""
    @Published var failed = false

    /// Said where "About you" is opened.
    var summary: String {
        guard loaded else { return "" }
        return switch facts.count {
        case 0: "Nothing learned yet"
        case 1: "1 fact learned"
        default: "\(facts.count) facts learned"
        }
    }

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
        takeOff(fact.id) { [weak self] in
            self?.facts.removeAll { $0.id == fact.id }
            let output = await Groot.run(["memory", "forget", fact.id])
            await self?.reload()
            if output.status != 0 { self?.fail(output.error) }
        }
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

struct AboutYou: View {
    static let title = "About you"

    @ObservedObject var model: MemoryModel
    let back: () -> Void

    var body: some View {
        LibraryPage(title: Self.title, back: back) {
        } content: {
            LibraryField(
                prompt: "Such as “Ariel is my manager”", button: "Remember", isBusy: model.busy,
                take: model.remember)
            LibraryWaiting(model: model)
            if model.loaded {
                LibraryRows {
                    if model.facts.isEmpty {
                        LibraryNote("Nothing yet. Tell Groot something about yourself, here or when you ask it something.")
                    }
                    ForEach(model.facts) { fact in
                        if fact.id != model.facts.first?.id { Divider().padding(.leading, 14) }
                        FactRow(
                            fact: fact, forgetting: model.leaving.contains(fact.id),
                            forget: { model.forget(fact) }, undo: { model.undo(fact.id) })
                    }
                }
            }
            if let profile = model.profile {
                HStack(spacing: 10) {
                    Text("Groot also reads what you wrote yourself in profile.md.")
                        .font(Typeface.detail)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Button("Open") { NSWorkspace.shared.open(URL(fileURLWithPath: profile)) }
                        .buttonStyle(.secondary)
                        .help("Open profile.md")
                }
                .padding(.horizontal, 4)
            }
        }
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
                UndoButton(action: undo)
            } else {
                IconButton(symbol: "trash", help: "Forget this", action: forget)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }
}
