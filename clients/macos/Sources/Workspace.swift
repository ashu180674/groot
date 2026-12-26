// Your workspaces, in the board's Notebook: what is in each, making and deleting
// them, and adding your own files for Groot to use. It reads and changes them only
// through `groot workspace`; Groot keeps its own copy of a file you add.
import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct Workspace: Decodable, Identifiable {
    let id, title, summary: String
    let documents: [WorkspaceDocument]
}

struct WorkspaceDocument: Decodable, Identifiable {
    let id, title, type, status, summary, updated: String
    /// Whether Groot has any text of it to read.
    let readable: Bool
    /// Groot's copy, for a file you added.
    let file: String?
    let size: Int?

    /// "PDF, 82 KB, 26 Dec 2026", or "Report, 26 Dec 2026".
    var about: String {
        var parts = [kind]
        if let size { parts.append(Int64(size).formatted(.byteCount(style: .file))) }
        if status == "archived" { parts.append("archived") }
        // Python writes microseconds, which the standard ISO style doesn't take.
        if let day = try? Date(String(updated.prefix(10)), strategy: .iso8601.year().month().day()) {
            parts.append(day.formatted(.dateTime.day().month(.abbreviated).year()))
        }
        return parts.joined(separator: ", ")
    }

    private var kind: String {
        guard let file else { return type.prefix(1).uppercased() + type.dropFirst() }
        let ending = (file as NSString).pathExtension
        return ending.isEmpty ? "File" : ending.uppercased()
    }

    var symbol: String {
        guard let file else { return type == "report" ? "doc.text.magnifyingglass" : "note.text" }
        guard let kind = UTType(filenameExtension: (file as NSString).pathExtension) else { return "doc" }
        if kind.conforms(to: .image) { return "photo" }
        return readable ? "doc.text" : "doc"
    }
}

@MainActor
final class WorkspaceModel: ReportingModel {
    @Published private(set) var spaces: [Workspace] = []
    @Published private(set) var loaded = false
    @Published private(set) var busy = false
    @Published var message = ""
    @Published var failed = false

    func reload() async {
        let output = await Groot.run(["workspace", "--json"])
        guard output.status == 0,
              let listing = try? JSONDecoder().decode([Workspace].self, from: Data(output.stdout.utf8))
        else { return fail("Couldn't load the workspaces. \(output.error)") }
        // A file that wasn't added stays said while the list is brought up to date.
        if !loaded { failed = false }
        spaces = listing
        loaded = true
    }

    /// Makes a workspace; false if it was refused.
    func make(_ title: String) async -> Bool {
        await change(["workspace", "new", "--", title], doing: "Making \(title)…")
    }

    func add(_ files: [URL], to space: Workspace) {
        guard !files.isEmpty, !busy else { return }
        let what = files.count == 1 ? files[0].lastPathComponent : "\(files.count) files"
        Task {
            _ = await change(
                ["workspace", "add", "--", space.id] + files.map { $0.path(percentEncoded: false) },
                doing: "Adding \(what)…")
        }
    }

    /// What to say yes to before a workspace goes, for good.
    func deleting(_ space: Workspace) -> BoardQuestion {
        let count = space.documents.count
        let what = count == 0 ? "It is empty."
            : "Its \(count == 1 ? "document goes" : "\(count) documents go") with it, and Groot's copies of your files."
        return deleting(space.id, title: space.title, what: what) {}
    }

    /// The same for one document; `then` runs as soon as you say yes.
    func deleting(_ document: WorkspaceDocument, then: @escaping () -> Void) -> BoardQuestion {
        let what = document.file == nil ? "Groot can no longer use it."
            : "Groot's copy goes. Your own file stays where it is."
        return deleting(document.id, title: document.title, what: what, then: then)
    }

    private func deleting(_ id: String, title: String, what: String, then: @escaping () -> Void) -> BoardQuestion {
        BoardQuestion(title: "Delete \(title)?", text: "\(what) This can't be undone.", yes: "Delete", isFinal: true) {
            then()
            Task { _ = await self.change(["workspace", "delete", "--yes", "--", id], doing: "Deleting \(title)…") }
        }
    }

    /// Ends with the command's own last line, such as "Added resume.pdf."
    private func change(_ command: [String], doing: String) async -> Bool {
        busy = true
        failed = false
        message = doing
        defer { busy = false }
        let output = await Groot.run(command)
        // Also after a failure: the files before the one that failed are in.
        await reload()
        guard output.status == 0 else {
            fail(output.error)
            return false
        }
        message = output.stdout.split(separator: "\n").last.map(String.init) ?? ""
        return true
    }

    private func fail(_ text: String) {
        failed = true
        message = text
    }
}

/// One workspace: its documents, and a place to drop files.
struct SpaceSection: View {
    let space: Workspace
    @ObservedObject var model: WorkspaceModel
    let open: (String) -> Void
    let ask: (BoardQuestion) -> Void
    @State private var isUnderFiles = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            LibraryHeading(title: space.title) {
                HStack(spacing: 4) {
                    IconButton(symbol: "doc.badge.plus", help: "Add files to \(space.title)", action: choose)
                    IconButton(symbol: "trash", help: "Delete \(space.title)") { ask(model.deleting(space)) }
                }
                .disabled(model.busy)
            }
            if !space.summary.isEmpty {
                Text(space.summary)
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 4)
            }
            LibraryRows {
                if space.documents.isEmpty { LibraryNote("Empty. Drop files here.") }
                ForEach(space.documents) { document in
                    if document.id != space.documents.first?.id { Divider().padding(.leading, 14) }
                    LibraryRow(symbol: document.symbol, title: document.title, detail: document.about) { open(document.id) }
                }
            }
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(Palette.accent, lineWidth: isUnderFiles ? 2 : 0)
            }
        }
        .dropDestination(for: URL.self) { urls, _ in
            let files = urls.filter(\.isFileURL)
            guard !files.isEmpty, !model.busy else { return false }
            model.add(files, to: space)
            return true
        } isTargeted: { isUnderFiles = $0 }
    }

    /// The board never brings the helper to the front, but a file chooser has to be
    /// there to type in: the app you were in comes back after it.
    private func choose() {
        let front = NSWorkspace.shared.frontmostApplication
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.message = "Groot keeps a copy in \(space.title)."
        panel.prompt = "Add"
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK { model.add(panel.urls, to: space) }
        front?.activate()
    }
}
