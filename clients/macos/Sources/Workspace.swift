// Settings → Workspace: every workspace Groot has, what is in each, and adding
// your own files for Groot to use. It reads and changes them only through
// `groot workspace`; Groot keeps its own copy of a file you add.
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
final class WorkspaceModel: ObservableObject {
    @Published var spaces: [Workspace] = []
    @Published var loaded = false
    @Published var busy = false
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

    func delete(_ id: String, title: String) {
        Task { _ = await change(["workspace", "delete", "--yes", "--", id], doing: "Deleting \(title)…") }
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

struct WorkspacePane: View {
    static let title = "Workspace"
    static let about = "Your notes, reports and files, for Groot to use in any task."

    @ObservedObject var model: WorkspaceModel
    @State private var draft = ""
    @State private var deleting: Deleting?

    private struct Deleting {
        let id, title, what: String
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            Card {
                HStack(spacing: 10) {
                    TextField("A new workspace, like “Job applications”", text: $draft)
                        .grootField()
                        .onSubmit(make)
                    Button("Make Workspace", action: make)
                        .buttonStyle(.primary)
                        .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty || model.busy)
                }
                .padding(14)
            }
            if model.loaded {
                if model.spaces.isEmpty {
                    note("No workspaces yet. Make one, then add files such as your resume.")
                }
                ForEach(model.spaces) { space in
                    SpaceCard(
                        space: space, busy: model.busy,
                        add: { model.add($0, to: space) },
                        deleteSpace: {
                            let count = space.documents.count
                            let what = count == 0 ? "It is empty."
                                : "Its \(count == 1 ? "document goes" : "\(count) documents go") with it, and Groot's copies of your files."
                            deleting = Deleting(id: space.id, title: space.title, what: what)
                        },
                        deleteDocument: {
                            let what = $0.file == nil ? "Groot can no longer use it."
                                : "Groot's copy goes. Your own file stays where it is."
                            deleting = Deleting(id: $0.id, title: $0.title, what: what)
                        })
                }
                note(
                    "Groot reads PDF, Word, PowerPoint and text files, and can attach any file. "
                        + "What it reads for a task goes to your model provider.")
            } else if model.failed {
                HStack {
                    note("Groot's service didn't answer.")
                    Spacer()
                    Button("Try Again") { Task { await model.reload() } }.buttonStyle(.secondary)
                }
            } else {
                ProgressView().controlSize(.small).padding(4)
            }
        }
        .task { await model.reload() }
        .alert(
            "Delete \(deleting?.title ?? "")?",
            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
            presenting: deleting
        ) { entry in
            Button("Delete", role: .destructive) { model.delete(entry.id, title: entry.title) }
            Button("Cancel", role: .cancel) {}
        } message: { entry in
            Text("\(entry.what) This can't be undone.")
        }
    }

    private func note(_ text: String) -> some View {
        Text(text)
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
    }

    private func make() {
        let title = draft.trimmingCharacters(in: .whitespaces)
        guard !title.isEmpty, !model.busy else { return }
        Task { if await model.make(title) { draft = "" } }
    }
}

/// One workspace: its documents, and a place to drop files.
private struct SpaceCard: View {
    let space: Workspace
    let busy: Bool
    let add: ([URL]) -> Void
    let deleteSpace: () -> Void
    let deleteDocument: (WorkspaceDocument) -> Void
    @State private var dropping = false

    var body: some View {
        Card {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(space.title).font(Typeface.button)
                    if !space.summary.isEmpty {
                        Text(space.summary)
                            .font(Typeface.detail)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Button("Add Files…", action: choose).buttonStyle(.secondary).disabled(busy)
                IconButton(symbol: "trash", help: "Delete \(space.title)", action: deleteSpace).disabled(busy)
            }
            .padding(14)
            if space.documents.isEmpty {
                Divider().padding(.leading, 14)
                Text("Empty. Drop files here.")
                    .font(Typeface.detail)
                    .foregroundStyle(.secondary)
                    .padding(14)
            }
            ForEach(space.documents) { document in
                Divider().padding(.leading, 14)
                row(document)
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous)
                .strokeBorder(Palette.accent, lineWidth: dropping ? 2 : 0)
        }
        .dropDestination(for: URL.self) { urls, _ in
            let files = urls.filter(\.isFileURL)
            guard !files.isEmpty, !busy else { return false }
            add(files)
            return true
        } isTargeted: { dropping = $0 }
    }

    private func row(_ document: WorkspaceDocument) -> some View {
        HStack(spacing: 10) {
            Image(systemName: document.symbol)
                .foregroundStyle(Palette.accent)
                .frame(width: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text(document.title).font(Typeface.body).lineLimit(1).truncationMode(.middle)
                if !document.summary.isEmpty {
                    Text(document.summary).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(2)
                }
                Text(document.about).font(Typeface.detail).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            // Only when the service, and so the copy, is on this Mac.
            if let file = document.file, FileManager.default.fileExists(atPath: file) {
                IconButton(symbol: "arrow.up.forward", help: "Open \(document.title)") {
                    NSWorkspace.shared.open(URL(fileURLWithPath: file))
                }
            }
            IconButton(symbol: "trash", help: "Delete \(document.title)") { deleteDocument(document) }
                .disabled(busy)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    private func choose() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.message = "Groot keeps a copy in \(space.title)."
        panel.prompt = "Add"
        if panel.runModal() == .OK { add(panel.urls) }
    }
}
