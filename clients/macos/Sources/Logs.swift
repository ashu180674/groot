// Everything Groot logs, in one window: the service, the voice runtime, this
// helper and OCP. Each writes its own file in the data directory's `logs/`
// (OCP keeps its own in the repo); the window tails them all and merges them by
// time. What goes into these files is names, ids, counts and times: never a
// question, an answer, a transcript, screen contents or a fill.

import AppKit
import SwiftUI

// MARK: Writing

/// Where a log line came from.
enum LogSource: String, CaseIterable, Identifiable {
    case service, voice, helper, model

    var id: String { rawValue }

    var title: String {
        switch self {
        case .service: "Service"
        case .voice: "Voice"
        case .helper: "Helper"
        case .model: "Model (OCP)"
        }
    }

    var file: URL? {
        switch self {
        case .service: LogFiles.directory?.appendingPathComponent("serve.log")
        case .voice: LogFiles.directory?.appendingPathComponent("voice.log")
        case .helper: LogFiles.directory?.appendingPathComponent("helper.log")
        case .model: URL(fileURLWithPath: Groot.repo + "/.ocp/ocp.log")
        }
    }
}

/// The log files: where they live, opening them to append, and keeping them small.
enum LogFiles {
    /// The data directory's `logs/`, known once the CLI has said where that is.
    nonisolated(unsafe) static var directory: URL?
    /// The conversation trace (`trace.db`), watched for changes by the timeline.
    nonisolated(unsafe) static var trace: URL?
    /// A file past this is moved aside to `<name>.1` (replacing the last one) when next opened.
    static let maxBytes: UInt64 = 10 * 1024 * 1024

    private static let stamp: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
        return formatter
    }()

    /// The same timestamp the service writes: local time, sortable as text.
    static func timestamp(_ date: Date = Date()) -> String { stamp.string(from: date) }

    /// Opens a log to append to, owner-only, after moving it aside if it grew too big.
    static func appending(to file: URL) -> FileHandle? {
        let manager = FileManager.default
        try? manager.createDirectory(
            at: file.deletingLastPathComponent(), withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700])
        if let size = (try? manager.attributesOfItem(atPath: file.path))?[.size] as? UInt64, size > maxBytes {
            let old = file.appendingPathExtension("1")
            try? manager.removeItem(at: old)
            try? manager.moveItem(at: file, to: old)
        }
        if !manager.fileExists(atPath: file.path) {
            manager.createFile(atPath: file.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        let handle = try? FileHandle(forWritingTo: file)
        _ = try? handle?.seekToEnd()
        return handle
    }
}

/// The helper's own log: what it started, what stopped, what went wrong.
enum HelperLog {
    private static let queue = DispatchQueue(label: "groot.helper-log")
    nonisolated(unsafe) private static var handle: FileHandle?
    /// Lines written before the log directory is known, flushed once it is.
    nonisolated(unsafe) private static var early: [String] = []

    /// Called once the CLI has said where the data directory is.
    static func open(in directory: URL) {
        queue.sync {
            guard LogFiles.directory != directory || handle == nil else { return }
            LogFiles.directory = directory
            try? handle?.close()
            handle = LogFiles.appending(to: directory.appendingPathComponent("helper.log"))
            for line in early { try? handle?.write(contentsOf: Data(line.utf8)) }
            early.removeAll()
        }
    }

    static func info(_ message: String) { write("INFO", message) }
    static func warning(_ message: String) { write("WARNING", message) }
    static func error(_ message: String) { write("ERROR", message) }

    private static func write(_ level: String, _ message: String) {
        let line = "\(LogFiles.timestamp()) \(level) helper: \(message)\n"
        queue.async {
            if let handle {
                try? handle.write(contentsOf: Data(line.utf8))
            } else if early.count < 500 {
                early.append(line)
            }
        }
    }
}

// MARK: Reading

struct LogLine: Identifiable {
    enum Level: Int, Comparable {
        case info, warning, error

        static func < (a: Level, b: Level) -> Bool { a.rawValue < b.rawValue }
    }

    let id: Int
    let source: LogSource
    /// Local "yyyy-MM-dd HH:mm:ss.SSS", or empty when the line carried none.
    let time: String
    let level: Level
    let text: String

    /// Just the time of day, for the row.
    var clock: String { time.count >= 23 ? String(time.dropFirst(11)) : time }
}

/// Turns the files' different shapes into lines: the service's and helper's
/// own format, OCP's JSON lines, uvicorn's older "INFO:     ..." and anything
/// else (a traceback's lines take the time and level of the line before).
enum LogParser {
    private static let iso: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }()

    static func parse(
        _ raw: Substring, source: LogSource, id: Int, previous: (time: String, level: LogLine.Level)?
    ) -> LogLine {
        let raw = raw.hasSuffix("\r") ? raw.dropLast() : raw
        if let line = stamped(raw, source: source, id: id) { return line }
        if raw.first == "{", let line = json(raw, source: source, id: id) { return line }
        var level = previous?.level ?? .info
        for (prefix, found) in [("ERROR", LogLine.Level.error), ("CRITICAL", .error), ("WARNING", .warning), ("INFO", .info)]
        where raw.hasPrefix(prefix + ":") {
            level = found
        }
        if raw.hasPrefix("Traceback") || raw.hasPrefix("groot: ") { level = .error }
        return LogLine(id: id, source: source, time: previous?.time ?? "", level: level, text: String(raw))
    }

    /// "2026-12-23 09:05:07.250 INFO name: message", the level optional.
    private static func stamped(_ raw: Substring, source: LogSource, id: Int) -> LogLine? {
        guard raw.count >= 24 else { return nil }
        let time = raw.prefix(23)
        let shape = Array(time.utf8)
        let digits: Set<Int> = [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18, 20, 21, 22]
        for index in 0..<23 {
            let byte = shape[index]
            let isDigit = byte >= 48 && byte <= 57
            if digits.contains(index) != isDigit { return nil }
        }
        guard shape[4] == 45, shape[10] == 32, shape[19] == 46 else { return nil }
        var rest = raw.dropFirst(24)
        var level = LogLine.Level.info
        let word = rest.prefix { $0 != " " }
        switch word {
        case "ERROR", "CRITICAL": level = .error
        case "WARNING": level = .warning
        default: break
        }
        if ["ERROR", "CRITICAL", "WARNING", "INFO", "DEBUG"].contains(word) {
            rest = rest.dropFirst(word.count).drop { $0 == " " }
        }
        if rest.hasPrefix("groot: ") || rest.hasPrefix("Traceback") { level = .error }
        return LogLine(id: id, source: source, time: String(time), level: level, text: String(rest))
    }

    /// OCP: {"ts": "...Z", "level": "info", "event": "...", ...}.
    private static func json(_ raw: Substring, source: LogSource, id: Int) -> LogLine? {
        guard let object = try? JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any] else {
            return nil
        }
        let time = (object["ts"] as? String).flatMap { iso.date(from: $0) }.map { LogFiles.timestamp($0) } ?? ""
        let level: LogLine.Level =
            switch (object["level"] as? String)?.lowercased() {
            case "error", "fatal": .error
            case "warn", "warning": .warning
            default: .info
            }
        let event = object["event"] as? String ?? ""
        let fields = object.keys.filter { !["ts", "level", "event"].contains($0) }.sorted().map { key in
            "\(key)=\(compact(object[key]))"
        }
        return LogLine(
            id: id, source: source, time: time, level: level,
            text: ([event] + fields).filter { !$0.isEmpty }.joined(separator: " "))
    }

    private static func compact(_ value: Any?) -> String {
        guard let value else { return "" }
        if let text = value as? String { return text }
        if JSONSerialization.isValidJSONObject(value),
            let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
        {
            return String(decoding: data, as: UTF8.self)
        }
        return "\(value)"
    }
}

/// Follows every log file while the window is open: the last part of each at
/// first, then what is appended, starting over when a file is moved aside.
@MainActor
final class LogsModel: ObservableObject {
    @Published private(set) var lines: [LogLine] = []
    @Published private(set) var missing: [LogSource] = []

    private var offsets: [LogSource: UInt64] = [:]
    private var partial: [LogSource: Data] = [:]
    private var last: [LogSource: (time: String, level: LogLine.Level)] = [:]
    private var nextID = 0
    private var timer: Timer?
    private static let firstRead: UInt64 = 512 * 1024
    private static let keep = 20_000

    func start() {
        reload()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
    }

    /// Reads every file afresh: the last part of each, merged by time.
    func reload() {
        offsets.removeAll()
        partial.removeAll()
        last.removeAll()
        var fresh: [LogLine] = []
        var absent: [LogSource] = []
        for source in LogSource.allCases {
            guard let read = read(source, fresh: true) else {
                absent.append(source)
                continue
            }
            fresh += read
        }
        // Each file is in order already; the id keeps it so among equal times.
        fresh.sort { ($0.time, $0.id) < ($1.time, $1.id) }
        lines = Array(fresh.suffix(Self.keep))
        missing = absent
    }

    private func poll() {
        var added: [LogLine] = []
        for source in LogSource.allCases { added += read(source, fresh: false) ?? [] }
        guard !added.isEmpty else { return }
        lines.append(contentsOf: added)
        if lines.count > Self.keep { lines.removeFirst(lines.count - Self.keep) }
    }

    private func read(_ source: LogSource, fresh: Bool) -> [LogLine]? {
        guard let file = source.file, let handle = try? FileHandle(forReadingFrom: file) else { return nil }
        defer { try? handle.close() }
        guard let size = try? handle.seekToEnd() else { return nil }
        var offset = offsets[source] ?? 0
        if fresh {
            offset = size > Self.firstRead ? size - Self.firstRead : 0
        } else if size < offset {
            // Moved aside and started over.
            offset = 0
            partial[source] = nil
        }
        guard size > offset else {
            offsets[source] = offset
            return []
        }
        try? handle.seek(toOffset: offset)
        var data = partial[source] ?? Data()
        data.append(handle.readData(ofLength: Int(size - offset)))
        offsets[source] = size
        if fresh && offset > 0, let newline = data.firstIndex(of: 10) {
            // Started mid-line: drop the piece.
            data.removeSubrange(...newline)
        }
        guard let end = data.lastIndex(of: 10) else {
            partial[source] = data
            return []
        }
        partial[source] = Data(data[data.index(after: end)...])
        let text = String(decoding: data[..<end], as: UTF8.self)
        var parsed: [LogLine] = []
        for raw in text.split(separator: "\n", omittingEmptySubsequences: true) {
            let line = LogParser.parse(raw, source: source, id: nextID, previous: last[source])
            nextID += 1
            last[source] = (line.time, line.level)
            parsed.append(line)
        }
        return parsed
    }
}

// MARK: The window

private enum LevelFilter: String, CaseIterable, Identifiable {
    case all = "All levels"
    case warnings = "Warnings and errors"
    case errors = "Errors only"

    var id: String { rawValue }

    var lowest: LogLine.Level {
        switch self {
        case .all: .info
        case .warnings: .warning
        case .errors: .error
        }
    }
}

/// Conversations (what was asked, done and said) or the raw log lines.
private struct LogsView: View {
    @ObservedObject var model: LogsModel
    @ObservedObject var timeline: TimelineModel
    @Binding var mode: LogsMode

    var body: some View {
        VStack(spacing: 0) {
            Picker("View", selection: $mode) {
                Text("Conversations").tag(LogsMode.conversations)
                Text("Raw logs").tag(LogsMode.raw)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            .padding(.top, 34)
            .padding(.bottom, 10)
            if mode == .conversations {
                ConversationTimeline(model: timeline)
            } else {
                RawLogsView(model: model)
            }
        }
        .tint(Palette.accent)
        .frame(minWidth: 760, minHeight: 460)
    }
}

enum LogsMode { case conversations, raw }

private struct RawLogsView: View {
    @ObservedObject var model: LogsModel
    /// nil: every source.
    @State private var source: LogSource?
    @State private var level = LevelFilter.all
    @State private var search = ""
    @State private var follow = true

    private var shown: [LogLine] {
        let needle = search.trimmingCharacters(in: .whitespaces)
        return model.lines.filter { line in
            (source == nil || line.source == source) && line.level >= level.lowest
                && (needle.isEmpty || line.text.localizedCaseInsensitiveContains(needle))
        }
    }

    var body: some View {
        let shown = shown
        VStack(spacing: 0) {
            toolbar
            Divider()
            lines(shown)
            Divider()
            footer(shown)
        }
    }

    private var toolbar: some View {
        HStack(spacing: 10) {
            Picker("Source", selection: $source) {
                Text("All").tag(LogSource?.none)
                ForEach(LogSource.allCases) { Text($0.title).tag(LogSource?.some($0)) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            Picker("Level", selection: $level) {
                ForEach(LevelFilter.allCases) { Text($0.rawValue).tag($0) }
            }
            .labelsHidden()
            .fixedSize()
            TextField("Search", text: $search)
                .textFieldStyle(.roundedBorder)
                .frame(minWidth: 140)
            Toggle("Follow", isOn: $follow).toggleStyle(.checkbox)
        }
        .padding(.horizontal, 14)
        .padding(.bottom, 10)
    }

    private func lines(_ shown: [LogLine]) -> some View {
        ScrollViewReader { proxy in
            ScrollView([.vertical, .horizontal]) {
                LazyVStack(alignment: .leading, spacing: 1) {
                    ForEach(shown) { line in
                        LogRow(line: line, showSource: source == nil).id(line.id)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 8)
                .textSelection(.enabled)
            }
            .background(Color(nsColor: .textBackgroundColor))
            .onChange(of: shown.last?.id) { _, last in
                if follow, let last { proxy.scrollTo(last, anchor: .bottom) }
            }
            .onChange(of: follow) { _, on in
                if on, let last = shown.last?.id { proxy.scrollTo(last, anchor: .bottom) }
            }
            .onAppear {
                if let last = shown.last?.id { proxy.scrollTo(last, anchor: .bottom) }
            }
        }
    }

    private func footer(_ shown: [LogLine]) -> some View {
        HStack(spacing: 12) {
            Text(summary(shown)).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(1)
            Spacer()
            Button("Copy") { copy(shown) }.buttonStyle(.secondary)
            Button("Reload") { model.reload() }.buttonStyle(.secondary)
            Button("Show in Finder") { reveal() }.buttonStyle(.secondary)
        }
        .padding(.horizontal, 14)
        .frame(minHeight: 44)
    }

    private func summary(_ shown: [LogLine]) -> String {
        var parts = ["\(shown.count) of \(model.lines.count) lines"]
        let errors = shown.filter { $0.level == .error }.count
        if errors > 0 { parts.append("\(errors) errors") }
        let missing = model.missing.filter { source == nil || $0 == source }
        if !missing.isEmpty { parts.append("no log yet: " + missing.map(\.title).joined(separator: ", ")) }
        return parts.joined(separator: " · ")
    }

    private func copy(_ shown: [LogLine]) {
        let text = shown.map { "\($0.time) [\($0.source.title)] \($0.text)" }.joined(separator: "\n")
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private func reveal() {
        let files = (source.map { [$0] } ?? LogSource.allCases).compactMap(\.file)
            .filter { FileManager.default.fileExists(atPath: $0.path) }
        if files.isEmpty, let directory = LogFiles.directory {
            NSWorkspace.shared.open(directory)
        } else {
            NSWorkspace.shared.activateFileViewerSelecting(files)
        }
    }
}

private struct LogRow: View {
    let line: LogLine
    let showSource: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(line.clock).foregroundStyle(.secondary).frame(width: 92, alignment: .leading)
            if showSource {
                Text(line.source.title).foregroundStyle(Palette.accent).frame(width: 84, alignment: .leading)
            }
            Text(line.text)
                .foregroundStyle(color)
                .fixedSize(horizontal: true, vertical: false)
        }
        .font(Typeface.code)
    }

    private var color: Color {
        switch line.level {
        case .error: Palette.problem
        case .warning: Palette.waiting
        case .info: .primary
        }
    }
}

@MainActor
final class LogsWindow: NSObject, NSWindowDelegate, ObservableObject {
    private var window: NSWindow!
    private let model = LogsModel()
    private let timeline = TimelineModel()
    /// Only the view on screen is kept up to date.
    @Published var mode = LogsMode.conversations {
        didSet { follow() }
    }

    override init() {
        super.init()
        let mode = Binding(get: { [unowned self] in self.mode }, set: { [unowned self] in self.mode = $0 })
        window = NSWindow(contentViewController: NSHostingController(
            rootView: ModeHost(window: self, model: model, timeline: timeline, mode: mode)))
        window.title = "Groot Logs"
        window.styleMask.insert(.fullSizeContentView)
        window.titlebarAppearsTransparent = true
        window.setContentSize(NSSize(width: 980, height: 640))
        window.isReleasedWhenClosed = false
        window.delegate = self
        if !window.setFrameUsingName("GrootLogs") { window.center() }
        window.setFrameAutosaveName("GrootLogs")
    }

    func show() {
        timeline.tracePath = LogFiles.trace
        if !window.isVisible { follow() }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    private func follow() {
        model.stop()
        timeline.stop()
        switch mode {
        case .conversations: timeline.start()
        case .raw: model.start()
        }
    }

    func windowWillClose(_ notification: Notification) {
        model.stop()
        timeline.stop()
    }
}

/// Re-renders the window when its mode changes.
private struct ModeHost: View {
    @ObservedObject var window: LogsWindow
    let model: LogsModel
    let timeline: TimelineModel
    let mode: Binding<LogsMode>

    var body: some View {
        LogsView(model: model, timeline: timeline, mode: mode)
            .followsTextSize()
    }
}

// MARK: Self-test

enum LogParserTests {
    static func run() -> Bool {
        func parse(_ raw: String, _ previous: (time: String, level: LogLine.Level)? = nil) -> LogLine {
            LogParser.parse(Substring(raw), source: .service, id: 0, previous: previous)
        }
        let own = parse("2026-12-23 09:05:07.250 WARNING groot.bootstrap: skipped MCP server x")
        let helper = parse("2026-12-23 09:05:08.000 ERROR helper: voice stopped")
        let stampedOnly = parse("2026-12-23 09:05:09.000 voice: listening")
        let traceback = parse("  File \"x.py\", line 3", (own.time, .error))
        let uvicorn = parse("INFO:     127.0.0.1:59484 - \"GET /health HTTP/1.1\" 200 OK")
        let ocp = parse(#"{"ts":"2026-12-22T19:38:16.685Z","level":"warn","event":"claude_ok","elapsed":3541}"#)
        let ocpTime = LogFiles.timestamp(ISO8601DateFormatter().date(from: "2026-12-22T19:38:16Z")!)
        let checks: [(String, Bool)] = [
            ("own line has its time", own.time == "2026-12-23 09:05:07.250"),
            ("own line has its level", own.level == .warning),
            ("own line drops the level word", own.text == "groot.bootstrap: skipped MCP server x"),
            ("clock is the time of day", own.clock == "09:05:07.250"),
            ("helper error is an error", helper.level == .error),
            ("a stamp without a level is info", stampedOnly.level == .info && stampedOnly.text == "voice: listening"),
            ("a traceback line follows the one before", traceback.time == own.time && traceback.level == .error),
            ("uvicorn's old lines are info", uvicorn.level == .info && uvicorn.time.isEmpty),
            ("OCP's time becomes local", ocp.time.hasPrefix(String(ocpTime.prefix(19)))),
            ("OCP's level is read", ocp.level == .warning),
            ("OCP's fields are shown", ocp.text == "claude_ok elapsed=3541"),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") logs: \(name)") }
        return checks.allSatisfy(\.1)
    }
}
