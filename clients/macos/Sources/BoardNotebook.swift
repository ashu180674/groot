// The board's Notebook: what Groot knows about you, and every workspace with its
// documents, drawn and searchable. You make and delete them here and add your own
// files (Workspace.swift, Memory.swift).
import SwiftUI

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
    let memory = MemoryModel()
    /// "About you" is open.
    @Published var showsYou = false
    @Published var words = ""
    @Published private(set) var found: [NotebookFound]?
    @Published private(set) var page: NotebookPage?
    @Published private(set) var problem = ""
    @Published private(set) var isOpening = false

    func reload() async {
        async let documents: Void = spaces.reload()
        async let facts: Void = memory.reload()
        _ = await (documents, facts)
    }

    func open(_ id: String) {
        isOpening = true
        Task {
            let output = await Groot.run(["workspace", "--json", "show", "--", id])
            isOpening = false
            page = try? JSONDecoder().decode(NotebookPage.self, from: Data(output.stdout.utf8))
            problem = page == nil ? "Couldn't open it. \(output.status == 0 ? "" : output.error)" : ""
        }
    }

    /// Back to the list, from a page or from "About you".
    func back() {
        page = nil
        showsYou = false
    }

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

    /// The document a page shows, when it is one of its own and not a part of another.
    func document(of page: NotebookPage) -> WorkspaceDocument? {
        spaces.spaces.lazy.flatMap(\.documents).first { $0.id == page.id }
    }
}

struct NotebookView: View {
    @ObservedObject var model: NotebookModel
    let ask: (BoardQuestion) -> Void

    var body: some View {
        Group {
            if model.showsYou {
                AboutYou(model: model.memory, back: model.back)
            } else if let page = model.page {
                LibraryPage(title: page.title, back: model.back) {
                    if let document = model.document(of: page) {
                        IconButton(symbol: "trash", help: "Delete \(page.title)") {
                            ask(model.spaces.deleting(document) { model.back() })
                        }
                    }
                } content: {
                    NotebookPageView(page: page)
                }
            } else {
                NotebookList(model: model, spaces: model.spaces, memory: model.memory, ask: ask)
            }
        }
        .overlay(alignment: .bottom) {
            if model.showsYou { ReportNotice(model: model.memory) } else { ReportNotice(model: model.spaces) }
        }
    }
}

private struct NotebookList: View {
    @ObservedObject var model: NotebookModel
    @ObservedObject var spaces: WorkspaceModel
    @ObservedObject var memory: MemoryModel
    let ask: (BoardQuestion) -> Void
    @State private var isMaking = false

    var body: some View {
        LibraryList(problem: model.problem) {
            HStack(spacing: 8) {
                TextField("Search your workspaces", text: $model.words).grootField()
                IconButton(symbol: "folder.badge.plus", help: "Make a workspace") { isMaking.toggle() }
            }
            if isMaking {
                LibraryField(prompt: "A new workspace, like “Job applications”", button: "Make", isBusy: spaces.busy) { title in
                    let isMade = await spaces.make(title)
                    if isMade { isMaking = false }
                    return isMade
                }
            }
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
            } else {
                LibraryRows {
                    LibraryRow(symbol: "person.crop.circle", title: AboutYou.title, detail: memory.summary) { model.showsYou = true }
                }
                LibraryWaiting(model: spaces)
                if spaces.loaded, spaces.spaces.isEmpty {
                    LibraryNote("No workspaces yet. Make one with the folder button, then drop files such as your resume on it, or ask Groot to keep notes on something.")
                }
                ForEach(spaces.spaces) { space in
                    SpaceSection(space: space, model: spaces, open: model.open, ask: ask)
                }
                if !spaces.spaces.isEmpty {
                    LibraryNote(
                        "Groot reads PDF, Word, PowerPoint and text files, and can attach any file. "
                            + "What it reads for a task goes to your model provider.")
                }
            }
        }
        .disabled(model.isOpening)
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
            // A file's is only the start of its text.
            if page.file == nil, let summary = page.summary, !summary.isEmpty {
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
