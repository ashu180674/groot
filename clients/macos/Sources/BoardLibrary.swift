// What there is to look through on the board at any time, without asking Groot:
// the notebook, the tools it made with their scripts, and what tools returned. It reads
// them only through `groot`; changing and deleting stay in Settings.
import SwiftUI

// MARK: - Notebook

/// A document, or one part of it, ready to draw.
struct NotebookPage: Decodable {
    struct Section: Decodable, Identifiable {
        let id, title: String
        let blocks: [BoardBlock]
        let more: Bool
    }

    struct Item: Decodable, Identifiable {
        let id, title: String
        let status, due: String?

        var isClosed: Bool { ["done", "cancelled", "archived"].contains(status ?? "") }
    }

    let id, title: String
    let summary, status, updated: String?
    let file: String?
    let blocks: [BoardBlock]
    let more: Bool
    let sections: [Section]
    let items: [Item]
}

/// Something found by searching: a document, or a part of one.
struct NotebookFound: Decodable, Identifiable {
    let id, kind, title: String
    let excerpt, summary: String?
}

@MainActor
final class NotebookModel: ObservableObject {
    let spaces = WorkspaceModel()
    @Published var words = ""
    @Published private(set) var found: [NotebookFound]?
    @Published private(set) var page: NotebookPage?
    @Published private(set) var problem = ""
    @Published private(set) var isOpening = false

    func open(_ id: String) {
        isOpening = true
        Task {
            let output = await Groot.run(["workspace", "--json", "show", "--", id])
            isOpening = false
            page = try? JSONDecoder().decode(NotebookPage.self, from: Data(output.stdout.utf8))
            problem = page == nil ? "Couldn't open it. \(output.status == 0 ? "" : output.error)" : ""
        }
    }

    func back() { page = nil }

    /// Everything with all of the words in it, once you stop typing.
    func search() async {
        let asked = words.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !asked.isEmpty else {
            found = nil
            return
        }
        try? await Task.sleep(for: .milliseconds(250))
        guard !Task.isCancelled else { return }
        let output = await Groot.run(["workspace", "--json", "find", "--", asked])
        guard !Task.isCancelled else { return }
        found = (try? JSONDecoder().decode([NotebookFound].self, from: Data(output.stdout.utf8))) ?? []
        problem = output.status == 0 ? "" : output.error
    }
}

struct NotebookView: View {
    @ObservedObject var model: NotebookModel

    var body: some View {
        if let page = model.page {
            LibraryPage(title: page.title, back: model.back) { NotebookPageView(page: page) }
        } else {
            NotebookList(model: model, spaces: model.spaces)
        }
    }
}

private struct NotebookList: View {
    @ObservedObject var model: NotebookModel
    @ObservedObject var spaces: WorkspaceModel

    var body: some View {
        LibraryList(problem: model.problem.isEmpty && spaces.failed ? spaces.message : model.problem) {
            TextField("Search everything in it", text: $model.words).grootField()
            if let found = model.found {
                LibraryRows {
                    if found.isEmpty { LibraryNote("Nothing has all of these words.") }
                    ForEach(found) { entry in
                        if entry.id != found.first?.id { Divider().padding(.leading, 14) }
                        LibraryRow(symbol: symbol(entry.kind), title: entry.title, detail: entry.excerpt ?? entry.summary ?? "") {
                            model.open(entry.id)
                        }
                    }
                }
            } else if spaces.loaded, spaces.spaces.isEmpty {
                LibraryNote("No workspaces yet. Ask Groot to keep notes on something, or add your own files in Settings.")
            } else {
                ForEach(spaces.spaces) { space in
                    VStack(alignment: .leading, spacing: 6) {
                        Text(space.title).font(Typeface.title).padding(.leading, 4)
                        LibraryRows {
                            if space.documents.isEmpty { LibraryNote("Nothing in it yet.") }
                            ForEach(space.documents) { document in
                                if document.id != space.documents.first?.id { Divider().padding(.leading, 14) }
                                LibraryRow(symbol: document.symbol, title: document.title, detail: document.about) {
                                    model.open(document.id)
                                }
                            }
                        }
                    }
                }
            }
        }
        .disabled(model.isOpening)
        .task { await spaces.reload() }
        .task(id: model.words) { await model.search() }
    }

    private func symbol(_ kind: String) -> String {
        switch kind {
        case "space": "tray.full"
        case "item": "checklist"
        default: "note.text"
        }
    }
}

private struct NotebookPageView: View {
    let page: NotebookPage

    var body: some View {
        BoardSheet {
            if let summary = page.summary, !summary.isEmpty {
                Text(summary).font(Typeface.detail).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            BoardBlocksView(blocks: page.blocks)
            if page.more { goesOn }
            if page.blocks.isEmpty, page.sections.isEmpty, page.items.isEmpty { LibraryNote("There is no text in it.") }
            if let file = page.file {
                Button("Open the File") { NSWorkspace.shared.open(URL(fileURLWithPath: file)) }.buttonStyle(.secondary)
            }
        }
        ForEach(page.sections) { section in
            BoardSheet {
                Text(section.title).font(Typeface.title)
                BoardBlocksView(blocks: section.blocks)
                if section.more { goesOn }
            }
        }
        if !page.items.isEmpty {
            BoardSheet {
                ForEach(page.items) { item in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: item.isClosed ? "checkmark.circle.fill" : "circle")
                            .font(Typeface.detail)
                            .foregroundStyle(item.isClosed ? Palette.accent : Color.secondary)
                        Text(item.title)
                            .font(Typeface.body)
                            .strikethrough(item.isClosed)
                            .foregroundStyle(item.isClosed ? Color.secondary : Color.primary)
                        Spacer(minLength: 0)
                        if let due = item.due { Tag(due) }
                        if let status = item.status, !["open", "done"].contains(status) { Tag(status) }
                    }
                }
            }
        }
    }

    private var goesOn: some View { LibraryNote("It goes on. This is only the first part.") }
}

// MARK: - Tools

struct ToolsView: View {
    @ObservedObject var model: MadeToolsModel
    @ObservedObject var outputs: OutputsModel
    @State private var shown: String?

    var body: some View {
        if let tool = model.tools.first(where: { $0.id == shown }) {
            LibraryPage(title: tool.title, back: { shown = nil }) { page(tool) }
                .task { await outputs.reload() }
        } else {
            LibraryList(problem: model.failed ? model.message : "") {
                if model.loaded, model.tools.isEmpty {
                    LibraryNote("Groot hasn't made any tools yet. It writes one when you ask for something it can't do.")
                }
                if !model.whyNot.isEmpty { LibraryNote(model.whyNot) }
                if !model.tools.isEmpty {
                    LibraryRows {
                        ForEach(model.tools) { tool in
                            if tool.id != model.tools.first?.id { Divider().padding(.leading, 14) }
                            LibraryRow(
                                symbol: tool.on ? "wrench.and.screwdriver" : "pause.circle", title: tool.title,
                                detail: tool.purpose + (tool.on ? "" : " Turned off.")) { shown = tool.id }
                        }
                    }
                }
            }
            .task { await model.reload() }
        }
    }

    @ViewBuilder private func page(_ tool: MadeTool) -> some View {
        BoardSheet {
            Text(tool.purpose).font(Typeface.body).fixedSize(horizontal: false, vertical: true)
            Text(tool.summary).font(Typeface.detail).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if !tool.uses.isEmpty {
                Text("Uses \(tool.uses.map(MadeTool.words).joined(separator: ", "))").font(Typeface.detail).foregroundStyle(.secondary)
            }
            if let warning = tool.warning {
                Label(warning, systemImage: "exclamationmark.triangle").font(Typeface.detail).foregroundStyle(Palette.waiting)
            }
            if !tool.lastError.isEmpty {
                Label("The last run failed (\(tool.lastError)).", systemImage: "exclamationmark.circle").font(Typeface.detail).foregroundStyle(Palette.problem)
            }
            ForEach(tool.timers) { timer in
                Label("\(timer.title): \(timer.repeats ?? MadeTool.moment(timer.next))", systemImage: "timer").font(Typeface.detail)
            }
        }
        BoardSheet {
            Text("Script").font(Typeface.title)
            ScriptView(script: tool.script)
        }
        let returned = outputs.all.filter { $0.madeTool == tool.name }
        if !returned.isEmpty {
            Text("What it returned").font(Typeface.title).padding(.leading, 4)
            ForEach(returned) { OutputView(output: $0, isOpen: $0.id == returned.first?.id) }
        }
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
            HStack(spacing: 8) {
                TextField("Filter by tool or question", text: $model.words).grootField()
                IconButton(symbol: "arrow.clockwise", help: "Look again") { Task { await model.reload() } }
            }
            if model.loaded, found.isEmpty {
                LibraryNote(model.all.isEmpty ? "No tool has returned anything in the last week." : "None of them.")
            }
            LazyVStack(spacing: 10) {
                ForEach(found) { OutputView(output: $0) }
            }
        }
        .task { await model.reload() }
    }
}

private struct OutputView: View {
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
                    ScriptView(script: output.arguments.pretty().trimmingCharacters(in: .newlines))
                    Text("Returned").font(Typeface.key).foregroundStyle(.secondary)
                }
                BoardBlocksView(blocks: output.blocks)
            }
        }
    }
}

// MARK: - Shared

/// A section's list, scrolled as one.
private struct LibraryList<Content: View>: View {
    var problem = ""
    @ViewBuilder let content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if !problem.isEmpty {
                    Label(problem, systemImage: "exclamationmark.circle").font(Typeface.detail).foregroundStyle(Palette.problem)
                }
                content
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14)
            .padding(.bottom, 14)
        }
        .scrollBounceBehavior(.basedOnSize)
    }
}

/// One thing opened from a list, with the way back.
private struct LibraryPage<Content: View>: View {
    let title: String
    let back: () -> Void
    @ViewBuilder let content: Content

    var body: some View {
        LibraryList {
            HStack(spacing: 8) {
                IconButton(symbol: "chevron.left", help: "Back", action: back)
                Text(title).font(Typeface.lead).fixedSize(horizontal: false, vertical: true)
            }
            content
        }
    }
}

/// Rows of one list, on one sheet.
private struct LibraryRows<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View { VStack(alignment: .leading, spacing: 0) { content }.onSheet() }
}

private struct LibraryRow: View {
    let symbol, title, detail: String
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack(spacing: 10) {
                Image(systemName: symbol).font(Typeface.body).foregroundStyle(Palette.accent).frame(width: 20)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(Typeface.body).lineLimit(2)
                    if !detail.isEmpty { Text(detail).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(2) }
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.system(size: 9, weight: .bold)).foregroundStyle(.tertiary)
            }
            .multilineTextAlignment(.leading)
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private struct LibraryNote: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
            .padding(14)
    }
}
