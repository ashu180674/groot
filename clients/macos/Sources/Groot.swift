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

    enum CodingKeys: String, CodingKey {
        case answer, proposals, speak, background
        case clientActions = "client_actions"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        answer = try values.decode(String.self, forKey: .answer)
        proposals = try values.decode([Proposal].self, forKey: .proposals)
        clientActions = try values.decode([ClientAction].self, forKey: .clientActions)
        speak = try values.decodeIfPresent(Bool.self, forKey: .speak) ?? true
        background = try values.decodeIfPresent(BackgroundTask.self, forKey: .background)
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

struct Proposal: Decodable {
    let id: String
    let tool: String
    let permission: String
    let arguments: [String: JSONValue]

    /// The tool in words: `create_hold` is "Create hold".
    var title: String { Self.words(tool) }

    /// What running it means, by its permission level.
    var consequence: String {
        if tool == "workspace__start_run" {
            return "Shares the brief and listed files with the agent provider. Usage may cost money."
        }
        if tool == "workspace__cancel_run" {
            return "Stops the run. Any usage so far still counts."
        }
        return switch permission {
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
        arguments.keys.sorted { Self.rank($0) == Self.rank($1) ? $0 < $1 : Self.rank($0) < Self.rank($1) }
            .map { key in
                let value = arguments[key]!.text
                return Row(name: Self.words(key), value: value, readable: ISODate.parse(value).map(ISODate.words))
            }
    }

    private static let leading = ["title", "summary", "subject", "to", "text", "start", "end", "due"]

    private static func rank(_ key: String) -> Int { leading.firstIndex(of: key) ?? leading.count }

    private static func words(_ name: String) -> String {
        let spaced = name.replacingOccurrences(of: "_", with: " ")
        return spaced.prefix(1).uppercased() + spaced.dropFirst()
    }
}

/// One change Groot made, from `groot history --json`.
struct HistoryEntry: Decodable, Identifiable {
    let at: String
    let what: String
    let detail: String
    let confirmed: Bool

    var id: String { at + what + detail }

    var date: Date? { ISODate.parse(at) }

    /// "14:05": the day is the list's heading.
    var time: String {
        guard let date else { return at }
        let formatter = DateFormatter()
        formatter.dateFormat = "HH:mm"
        return formatter.string(from: date)
    }
}

/// The date-times the service sends (ISO 8601, with or without fractions of a second).
enum ISODate {
    static func parse(_ text: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = formatter.date(from: text) { return date }
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: text)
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
    case text(String)

    var text: String {
        switch self { case .text(let value): value }
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let value = try? container.decode(String.self) {
            self = .text(value)
        } else if let value = try? container.decode(Double.self) {
            self = .text(value == value.rounded() ? String(Int(value)) : String(value))
        } else if let value = try? container.decode(Bool.self) {
            self = .text(String(value))
        } else if let value = try? container.decode([JSONValue].self) {
            self = .text(value.map(\.text).joined(separator: ", "))
        } else {
            self = .text("(not shown)")
        }
    }
}
