// A private pipe to one voice runtime. Commands and events never go to a log.
import Foundation

struct VoiceEvent: Decodable {
    let event: String
    let state: String?
    let armed: Bool?
    let level: Float?
    let text: String?
    let message: String?
    let reply: Reply?
    let turn: Int?
    let id: String?
    // Of a question or a word to the running task: the open microphone heard
    // it, not said to Groot by name.
    let overhearing: Bool?
    // Of a word to the running task: what it does to it ("stop", "correction").
    let intent: String?
    // Of a reply to a card: it sounds like an answer to it, not other talk.
    let addressed: Bool?
    // A model download: how far along it is, and whether it is in place.
    let percent: Int?
    let ready: Bool?
}

/// Where downloading the speech models stands, for Settings and the menu.
struct VoiceSetup {
    let message: String
    let percent: Int?
    var ready = false
    var failed = false
    var finished = false
}

/// Whether Groot says its responses aloud: the helper's own choice, kept on this
/// Mac. Off, the same words are only shown: larger, and for longer.
enum VoiceOutput {
    static let key = "spokenResponses"

    static var isOn: Bool { UserDefaults.standard.object(forKey: key) as? Bool ?? true }

    static func toggle() { UserDefaults.standard.set(!isOn, forKey: key) }

    /// How much larger a response is written, on top of the chosen text size.
    static func textScale(on: Bool = isOn) -> CGFloat { on ? 1 : 1.3 }
}

@MainActor
final class VoiceLink {
    private var process: Process?
    private var input: FileHandle?
    private var failures = 0
    private var retry: Task<Void, Never>?
    private var question: (id: String, answer: (String, Bool) -> Void)?
    private(set) var ready = false
    private(set) var issue: String?
    /// What the runtime was last told about saying responses aloud.
    private var outputOn = true
    /// Whether this start downloaded a model, so its outcome is worth telling.
    private var settingUp = false
    var receive: ((VoiceEvent) -> Void)?
    var disconnected: (() -> Void)?
    var setupChanged: ((VoiceSetup) -> Void)?

    func start() {
        guard process == nil else { return }
        let child = Process()
        child.executableURL = URL(fileURLWithPath: Groot.repo + "/.venv/bin/groot")
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = Groot.toolPath
        child.environment = environment
        child.arguments = ["voice", "--stdio", "--fill", "--control"]
        child.currentDirectoryURL = URL(fileURLWithPath: Groot.repo)
        let commands = Pipe(), events = Pipe(), errors = Pipe()
        child.standardInput = commands
        child.standardOutput = events
        child.standardError = errors
        let started = Date()
        do {
            try child.run()
        } catch {
            issue = "Unable to start voice. Check Groot’s installation."
            return
        }
        process = child
        input = commands.fileHandleForWriting
        HelperLog.info("voice runtime started (pid \(child.processIdentifier))")
        // Drain stderr into voice.log: the runtime's log lines, state changes and
        // errors (it never writes transcripts there). Its last line is the issue
        // to show when it stops.
        let log = LogFiles.directory.flatMap { LogFiles.appending(to: $0.appendingPathComponent("voice.log")) }
        DispatchQueue.global().async { [weak self] in
            let message = Self.drain(errors.fileHandleForReading, into: log)
            try? log?.close()
            child.waitUntilExit()
            let note = "voice runtime exited with status \(child.terminationStatus)"
            if child.terminationStatus == 0 || child.terminationReason == .uncaughtSignal {
                HelperLog.info(note)
            } else {
                HelperLog.warning(note)
            }
            DispatchQueue.main.async {
                guard let self, self.process === child else { return }
                self.stop()
                self.issue = message?.hasPrefix("groot: ") == true ? message : "Voice stopped unexpectedly."
                if self.settingUp, let issue = self.issue {
                    self.settingUp = false
                    self.setupChanged?(VoiceSetup(message: issue, percent: nil, failed: true))
                }
                self.failures = Date().timeIntervalSince(started) < 15 ? self.failures + 1 : 0
                if self.failures < 3 {
                    self.retry = Task {
                        try? await Task.sleep(for: .seconds(2))
                        if !Task.isCancelled { self.start() }
                    }
                }
            }
        }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var buffer = Data()
            while true {
                let chunk = events.fileHandleForReading.availableData
                if chunk.isEmpty { return }
                buffer.append(chunk)
                while let end = buffer.firstIndex(of: 10) {
                    let line = buffer[..<end]
                    buffer.removeSubrange(...end)
                    guard let event = try? JSONDecoder().decode(VoiceEvent.self, from: line) else { continue }
                    DispatchQueue.main.async {
                        guard let self, self.process === child else { return }
                        self.handle(event)
                    }
                }
            }
        }
    }

    /// Copies each line to the log, stamped when it arrives unless it already
    /// carries a time, until the pipe closes; returns the last line.
    nonisolated private static func drain(_ pipe: FileHandle, into log: FileHandle?) -> String? {
        var buffer = Data()
        var last: String?
        while true {
            let chunk = pipe.availableData
            if chunk.isEmpty { break }
            buffer.append(chunk)
            while let end = buffer.firstIndex(of: 10) {
                let line = String(decoding: buffer[..<end], as: UTF8.self)
                buffer.removeSubrange(...end)
                guard !line.isEmpty else { continue }
                last = line
                let stamped = line.first?.isNumber == true ? line : "\(LogFiles.timestamp()) \(line)"
                try? log?.write(contentsOf: Data((stamped + "\n").utf8))
            }
        }
        if !buffer.isEmpty { last = String(decoding: buffer, as: UTF8.self) }
        return last
    }

    func stop() {
        retry?.cancel()
        question = nil
        ready = false
        try? input?.close()
        input = nil
        process = nil
        disconnected?()
    }

    func restart() async {
        let old = process
        stop()
        failures = 0
        for _ in 0..<30 where old?.isRunning == true {
            try? await Task.sleep(for: .milliseconds(100))
        }
        if old?.isRunning == true {
            old?.terminate()
            for _ in 0..<30 where old?.isRunning == true {
                try? await Task.sleep(for: .milliseconds(100))
            }
        }
        if let old, old.isRunning {
            kill(old.processIdentifier, SIGKILL)
            for _ in 0..<10 where old.isRunning {
                try? await Task.sleep(for: .milliseconds(50))
            }
        }
        start()
    }

    func send(_ command: String, _ fields: JSON = [:]) {
        guard ready, let input, process?.isRunning == true else { return }
        var message = fields
        message["command"] = command
        guard var line = try? JSONSerialization.data(withJSONObject: message) else { return }
        line.append(10)
        try? input.write(contentsOf: line)
    }

    /// Tells the runtime when spoken responses were turned on or off. Any change to
    /// the app's settings calls this.
    func followOutput() {
        guard ready, outputOn != VoiceOutput.isOn else { return }
        outputOn = VoiceOutput.isOn
        send("voice_output", ["on": outputOn])
    }

    // A spoken reply belongs to exactly one visible Mac step. Proposed writes
    // are reviewed separately and never use this path.
    // `answer` gets what was said and whether it sounds meant for the card.
    func ask(_ prompt: String, answer: @escaping (String, Bool) -> Void) {
        let id = UUID().uuidString
        question = (id, answer)
        send("say", ["id": id, "text": prompt])
    }

    func endQuestion() {
        question = nil
        send("hear_stop")
    }

    private func handle(_ event: VoiceEvent) {
        if event.event == "setup", let message = event.message {
            // Until voice is ready, the download is what the menu and the
            // hotkeys report; a model already in place needs no mention.
            if event.ready != true {
                settingUp = true
                issue = message
            }
            if settingUp {
                setupChanged?(VoiceSetup(message: message, percent: event.percent,
                                         ready: event.ready == true))
            }
            return
        }
        if event.event == "ready" {
            ready = true
            issue = nil
            // A new runtime speaks until it is told not to.
            outputOn = true
            followOutput()
            if settingUp {
                settingUp = false
                setupChanged?(VoiceSetup(message: "Voice is ready.", percent: 100, ready: true, finished: true))
            }
        }
        if event.event == "said" || event.event == "heard_one" {
            guard let current = question, current.id == event.id else { return }
            if let text = event.text { current.answer(text, event.addressed == true) }
            if question?.id == current.id { send("hear_one", ["id": current.id]) }
            return
        }
        receive?(event)
    }
}
