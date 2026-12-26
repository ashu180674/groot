// Running `groot` commands, and the shapes of what they print.

import AppKit

enum Groot {
    static let repo = Bundle.main.object(forInfoDictionaryKey: "GrootRepo") as? String ?? ""
    /// Where `node` and `claude` were when the helper was built: apps opened at
    /// login get a bare PATH, and OCP needs both.
    static let toolPath = Bundle.main.object(forInfoDictionaryKey: "GrootToolPath") as? String
        ?? "/usr/bin:/bin:/usr/sbin:/sbin"

    struct Output {
        let status: Int32
        let stdout: String
        let stderr: String

        /// The CLI's own one-line error ("groot: ..."), without the prefix.
        var error: String {
            let line = stderr.split(separator: "\n").last.map(String.init) ?? "it failed"
            return line.hasPrefix("groot: ") ? String(line.dropFirst(7)) : line
        }
    }

    /// Runs `groot <args>` off the main thread. `started` gets the process so it
    /// can be interrupted by Esc. Sensitive input stays out of process arguments.
    /// With `line`, each line of output goes there as it is printed, on the main
    /// thread, and all of them before this returns.
    static func run(
        _ args: [String], input: String? = nil, started: ((Process) -> Void)? = nil,
        line: ((Data) -> Void)? = nil
    ) async -> Output {
        await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: repo + "/.venv/bin/groot")
                process.arguments = args
                process.currentDirectoryURL = URL(fileURLWithPath: repo)
                let out = Pipe()
                let err = Pipe()
                process.standardOutput = out
                process.standardError = err
                let pipe = Pipe()
                process.standardInput = input == nil ? FileHandle.nullDevice : pipe
                do {
                    try process.run()
                } catch {
                    continuation.resume(
                        returning: Output(status: -1, stdout: "", stderr: "Groot is not installed in \(repo)"))
                    return
                }
                if let input {
                    try? pipe.fileHandleForWriting.write(contentsOf: Data((input + "\n").utf8))
                    try? pipe.fileHandleForWriting.close()
                }
                if let started { DispatchQueue.main.async { started(process) } }
                if let line { lines(of: out.fileHandleForReading) { data in DispatchQueue.main.async { line(data) } } }
                let stdout = out.fileHandleForReading.readDataToEndOfFile()
                let stderr = err.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                if process.terminationStatus != 0, process.terminationReason == .exit {
                    // The subcommand and the CLI's own error line: never its input or output.
                    let line = String(decoding: stderr, as: UTF8.self).split(separator: "\n").last ?? ""
                    HelperLog.warning("groot \(args.first ?? "") exited \(process.terminationStatus): \(line)")
                }
                continuation.resume(
                    returning: Output(
                        status: process.terminationStatus,
                        stdout: String(decoding: stdout, as: UTF8.self),
                        stderr: String(decoding: stderr, as: UTF8.self)))
            }
        }
    }
}

/// Hands over each line of `pipe` until it closes.
private func lines(of pipe: FileHandle, _ handle: (Data) -> Void) {
    var buffer = Data()
    while case let chunk = pipe.availableData, !chunk.isEmpty {
        buffer.append(chunk)
        while let end = buffer.firstIndex(of: 10) {
            handle(Data(buffer[..<end]))
            buffer.removeSubrange(...end)
        }
    }
}

func chime(_ name: String) {
    NSSound(named: NSSound.Name(name))?.play()
}

struct HelperError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

struct ClientSettings: Decodable {
    let serviceHealthUrl: String
    let startService: Bool
    let ocpHealthUrl: String?
    let logDir: String
    let tmpDir: String
    let helperLinkPath: String
    let tracePath: String?

    enum CodingKeys: String, CodingKey {
        case serviceHealthUrl = "service_health_url"
        case startService = "start_service"
        case ocpHealthUrl = "ocp_health_url"
        case logDir = "log_dir"
        case tmpDir = "tmp_dir"
        case helperLinkPath = "helper_link_path"
        case tracePath = "trace_path"
    }
}

/// What `groot ask --json` prints: the answer, proposals and anything for the
/// helper to do on this Mac.
struct Reply: Decodable {
    struct ClientAction: Decodable {
        let kind: String
        let text: String
    }

    /// A task that goes on in the background, for the helper to follow.
    struct BackgroundTask: Decodable {
        let id: String
        let title: String
    }

    let answer: String
    let proposals: [Proposal]
    let clientActions: [ClientAction]
    /// False when a task on this Mac plainly worked: shown, not read aloud.
    let speak: Bool
    let background: BackgroundTask?
    let outcome: String?
    /// An emoji for talk that wasn't meant for Groot, now and then; then there is no answer.
    let reaction: String?

    /// The work goes on without the user: how it ended comes later, through
    /// the voice runtime (`finished`).
    var goesOn: Bool { outcome == "background" }

    enum CodingKeys: String, CodingKey {
        case answer, proposals, speak, background, outcome, reaction
        case clientActions = "client_actions"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        answer = try values.decode(String.self, forKey: .answer)
        proposals = try values.decode([Proposal].self, forKey: .proposals)
        clientActions = try values.decode([ClientAction].self, forKey: .clientActions)
        speak = try values.decodeIfPresent(Bool.self, forKey: .speak) ?? true
        background = try values.decodeIfPresent(BackgroundTask.self, forKey: .background)
        outcome = try values.decodeIfPresent(String.self, forKey: .outcome)
        reaction = try values.decodeIfPresent(String.self, forKey: .reaction).flatMap { $0.isEmpty ? nil : $0 }
    }

    var fill: String? { clientActions.first { $0.kind == "fill" }?.text }
}

/// One line of `groot background <id>`: what happens to a task in the
/// background, until its result or an error.
struct BackgroundLine: Decodable {
    let started: Bool?
    let step: String?
    let paused: Bool?
    let result: Reply?
    let error: String?
}

/// What `groot confirm --json` prints: how it went and what the tool said.
struct ActionOutcome: Decodable {
    let status: String
    let output: String
}

struct Proposal: Decodable {
    let id: String
    let tool: String
    let permission: String
    let arguments: [String: JSONValue]
    /// Proposed after reading other people's text, which may have asked for it.
    let tainted: Bool?

    /// Whether it saves a tool Groot wrote for itself, which has a card of its own.
    var isMadeTool: Bool { tool.hasPrefix("toolbox__save_tool") }

    /// The tool in words: `create_hold` is "Create hold".
    var title: String {
        guard isMadeTool, let name = arguments["name"]?.text else { return Self.words(tool) }
        return "\(arguments["tool_id"] == nil ? "New tool" : "Changed tool"): \(MadeTool.words(name))"
    }

    /// What running it means, by its permission level.
    var consequence: String {
        if tool == "workspace__start_run" {
            return "Shares the brief and listed entries and files with the agent provider. Usage may cost money."
        }
        if isMadeTool {
            return "Groot wrote this tool. Run saves it, runs it now and keeps it for next time."
        }
        if tool == "workspace__cancel_run" {
            return "Stops the run. Any usage so far still counts."
        }
        return switch permission {
        case "private_write": "Changes only what Groot keeps for you. You can undo it."
        case "reversible_write": "Changes something outside Groot. You can undo it."
        case "irreversible_write": "Changes something outside Groot. It can't be undone."
        case "physical": "Acts on something in the physical world."
        default: "Permission: \(permission)."
        }
    }

    /// One argument: its value exactly as stored, and for a date-time also in words.
    struct Row {
        let name: String
        let value: String
        /// "Tue 22 Dec 2026, 14:00" for an ISO date-time; the stored value still shows below it.
        let readable: String?
    }

    /// Every argument, in a fixed order, shown in full: what it is first, then
    /// when (start before end), then the rest alphabetically.
    var rows: [Row] {
        if isMadeTool { return madeToolRows }
        return arguments.keys.sorted { Self.rank($0) == Self.rank($1) ? $0 < $1 : Self.rank($0) < Self.rank($1) }
            .map { key in
                let value = arguments[key]!.text
                return Row(name: Self.words(key), value: value, readable: ISODate.parse(value).map(ISODate.words))
            }
    }

    /// What a tool Groot wrote may reach, said also when that is nothing. Its script
    /// is shown below these.
    private var madeToolRows: [Row] {
        func row(_ name: String, _ key: String, none: String = "none") -> Row {
            let value = arguments[key]?.text ?? ""
            return Row(name: name, value: value.isEmpty ? none : value, readable: nil)
        }
        let uses = arguments["uses"]?.items ?? []
        return [
            row("What it does", "purpose"),
            row("May read websites", "sites"),
            row("May read folders", "folders"),
            Row(name: "Uses", value: uses.isEmpty ? "nothing else of Groot's" : uses.map(MadeTool.words).joined(separator: ", "), readable: nil),
            Row(name: "Takes", value: takes.isEmpty ? "nothing" : takes, readable: nil),
            row("First run", "first_run", none: "as it is"),
        ] + (arguments["changes"]?.text == "true" ? [Row(name: "Also", value: "Can change things with the tools it uses", readable: nil)] : [])
    }

    /// What it is called with: "to (text), days (whole number, 7 if left out)".
    private var takes: String {
        guard case .list(let parameters)? = arguments["parameters"] else { return "" }
        return parameters.compactMap { parameter in
            guard case .fields(let about) = parameter, let name = about["name"]?.text else { return nil }
            var kind = Self.kinds[about["type"]?.text ?? ""] ?? "text"
            if let preset = about["default"], case .text(let value) = preset { kind += ", \(value) if left out" }
            return "\(name) (\(kind))"
        }
        .joined(separator: ", ")
    }

    private static let kinds = ["str": "text", "int": "whole number", "float": "number", "bool": "yes or no"]

    var script: String? { isMadeTool ? arguments["script"]?.text : nil }

    /// Said when the new tool could take something of yours to a website.
    var warning: String? {
        guard isMadeTool else { return nil }
        return MadeTool.warning(
            sites: arguments["sites"]?.items ?? [], folders: arguments["folders"]?.items ?? [],
            uses: arguments["uses"]?.items ?? [])
    }

    private static let leading = ["current_title", "current_start", "title", "summary", "subject", "to", "text", "start", "end", "due"]

    private static func rank(_ key: String) -> Int { leading.firstIndex(of: key) ?? leading.count }

    private static func words(_ name: String) -> String {
        let spaced = name.replacingOccurrences(of: "_", with: " ")
        return spaced.prefix(1).uppercased() + spaced.dropFirst()
    }
}

/// One change Groot made, from `groot history --json`.
struct HistoryEntry: Decodable {
    let at: String
    let what: String
    let detail: String
    let confirmed: Bool
    /// Confirmed, but it did not work. Missing from a service that is not up to date.
    let failed: Bool?

    var date: Date? { ISODate.parse(at) }

    /// "14:05": the day is the list's heading.
    var time: String {
        guard let date else { return at }
        let formatter = DateFormatter()
        formatter.dateFormat = "HH:mm"
        return formatter.string(from: date)
    }
}

/// The times in lists of Groot's own, which arrive as "Fri 18 Dec 2026 18:00", local.
enum ListedMoment {
    /// "Today, 18:00" or "Fri 18 Dec, 18:00", with the year only when it isn't this one.
    static func words(_ text: String) -> String {
        let reader = DateFormatter()
        reader.locale = Locale(identifier: "en_US_POSIX")
        reader.dateFormat = "EEE dd MMM yyyy HH:mm"
        guard let date = reader.date(from: text) else { return text }
        let calendar = Calendar.current
        let writer = DateFormatter()
        writer.dateFormat = "HH:mm"
        let time = writer.string(from: date)
        if calendar.isDateInToday(date) { return "Today, \(time)" }
        if calendar.isDateInYesterday(date) { return "Yesterday, \(time)" }
        if calendar.isDateInTomorrow(date) { return "Tomorrow, \(time)" }
        writer.dateFormat = calendar.isDate(date, equalTo: .now, toGranularity: .year) ? "EEE d MMM, HH:mm" : "EEE d MMM yyyy, HH:mm"
        return writer.string(from: date)
    }
}

/// The date-times the service sends (ISO 8601, with or without fractions of a second),
/// and those in a proposal, which are local and carry no offset.
enum ISODate {
    static func parse(_ text: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = formatter.date(from: text) { return date }
        formatter.formatOptions = [.withInternetDateTime]
        if let date = formatter.date(from: text) { return date }
        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX")
        for format in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
            local.dateFormat = format
            if let date = local.date(from: text) { return date }
        }
        return nil
    }

    /// "Tue 22 Dec 2026, 14:00", in this Mac's time zone.
    static func words(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "EEE d MMM yyyy, HH:mm"
        return formatter.string(from: date)
    }

    /// "Today", "Yesterday", or "Friday 18 Dec".
    static func day(_ date: Date) -> String {
        let calendar = Calendar.current
        if calendar.isDateInToday(date) { return "Today" }
        if calendar.isDateInYesterday(date) { return "Yesterday" }
        let formatter = DateFormatter()
        formatter.dateFormat = "EEEE d MMM"
        return formatter.string(from: date)
    }
}

/// Arguments are shown, never interpreted, so any JSON value becomes text.
enum JSONValue: Decodable {
    case nothing
    case text(String)
    case list([JSONValue])
    case fields([String: JSONValue])

    /// All of it, on one line.
    var text: String {
        switch self {
        case .nothing: "none"
        case .text(let value): value
        case .list(let items): items.map(\.text).joined(separator: ", ")
        case .fields(let fields): fields.keys.sorted().map { "\($0): \(fields[$0]!.text)" }.joined(separator: ", ")
        }
    }

    var items: [String] {
        if case .list(let items) = self { return items.map(\.text) }
        return []
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .nothing
        } else if let value = try? container.decode(String.self) {
            self = .text(value)
        } else if let value = try? container.decode(Double.self) {
            self = .text(value == value.rounded() ? String(Int(value)) : String(value))
        } else if let value = try? container.decode(Bool.self) {
            self = .text(String(value))
        } else if let value = try? container.decode([JSONValue].self) {
            self = .list(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .fields(value)
        } else {
            self = .text("(not shown)")
        }
    }
}
