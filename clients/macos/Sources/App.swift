// The menu bar helper owns hotkeys, the panel and guarded Mac actions.
// VoiceLink drives the shared on-device runtime. --listen and --transcribe run
// Apple's recognizer here, and --mic records the microphone for the runtime,
// all without starting the app.

import AVFoundation
import AppKit
import ServiceManagement

@MainActor
final class App: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private var hotkeys: Hotkeys?
    private let voice = VoiceLink()
    private var armed = false {
        didSet { control.inSession = armed }
    }
    private var voiceAnswering = false
    private var voiceScreen: URL?
    /// What was heard for the voice question in flight, to show beside a quiet reply.
    private var voiceQuestion = ""
    private var settingsWindow: SettingsWindow?
    private var logsWindow: LogsWindow?
    private var typedBusy = false
    /// Counts typed questions, so one that made way for the next leaves it alone.
    private var typedTurn = 0
    /// The service being told that the last question makes way for the next.
    private var makingWay: Task<Void, Never>?
    /// What the voice question asked for goes on in the background.
    private var voiceGoesOn = false
    private var tmpDir: URL?
    private var holding: Hotkeys.Key?
    private var pressedAt = Date.distantPast
    /// Captured at the press of ⌥⇧S, while the user speaks.
    private var screenCapture: Task<URL?, Never>?
    /// The field focused at the press: where a fill goes.
    private var focus: FocusTarget?
    private var answering: Process?
    private var sessionKeyDown = false
    private var stopped = false
    private var status = BuddyState.idle
    private var proposals: [Proposal] = []
    private var services: [Supervised] = []
    /// Groot's state, shown by every seedling: the buddy, the panel's and the menu bar's.
    private let seedling = SeedlingModel()
    private let buddy: Buddy
    private let panel: Panel
    private let board: Board
    private let control: Controller
    private lazy var background = BackgroundController(panel: panel) { [weak self] in self?.isQuiet ?? false }
    private let browsersAhead = BrowsersAhead()
    /// Tasks in the background, oldest first: the one worked on, then those waiting for it.
    private var behind: [BackgroundRun] = []
    private var controlServer: ControlServer?
    /// Where a typed question came from: the app in front and the field it had
    /// focused, noted as the panel opened.
    private var typedFront: pid_t?
    private var typedTarget: FocusTarget?
    private static let shortestHold: TimeInterval = 0.3

    override init() {
        buddy = Buddy(model: seedling)
        panel = Panel(model: PanelModel(seedling: seedling))
        board = Board(seedling: seedling, todos: panel.model.todos)
        control = Controller(panel: panel)
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        Appearance.saved.apply()
        panel.model.actions = PanelActions(
            ask: { [weak self] question, includeWindow in self?.submitTyped(question, includeWindow: includeWindow) },
            review: { [weak self] proposal in self?.panel.show(.review(proposal)) },
            decide: { [weak self] proposal, run in self?.decide(proposal, run: run) },
            close: { [weak self] in self?.panel.hide() })
        setStatus(.idle)
        statusItem.menu = NSMenu()
        statusItem.menu?.delegate = self
        hotkeys = Hotkeys(
            // Carbon delivers hotkey events on the main thread.
            onPress: { [weak self] key in MainActor.assumeIsolated { self?.pressed(key) } },
            onRelease: { [weak self] key in MainActor.assumeIsolated { self?.released(key) } })
        control.voice = voice
        control.start()
        buddy.visibilityChanged = { [weak self] place in self?.control.buddyMoved(to: place) }
        voice.receive = { [weak self] event in self?.voiceEvent(event) }
        NotificationCenter.default.addObserver(
            forName: UserDefaults.didChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.voice.followOutput() }
        }
        voice.setupChanged = { [weak self] setup in self?.settingsWindow?.voiceSetup(setup) }
        voice.disconnected = { [weak self] in
            guard let self else { return }
            self.armed = false
            let capture = self.screenCapture
            self.screenCapture = nil
            if let capture { Task { Self.discard(await capture.value) } }
            self.holding = nil
            self.finishVoice()
            if !self.typedBusy { self.setStatus(.idle) }
        }
        AVCaptureDevice.requestAccess(for: .audio) { _ in }
        browsersAhead.start()
        HelperLog.info("helper launched from \(Bundle.main.bundlePath)")
        Task { await configure(service: true, client: true) }
    }

    private func configure(service: Bool, client: Bool) async {
        let output = await Groot.run(["client-settings"])
        guard output.status == 0, let data = output.stdout.data(using: .utf8),
              let settings = try? JSONDecoder().decode(ClientSettings.self, from: data)
        else {
            problem("Groot could not read its settings. \(output.error)")
            return
        }
        HelperLog.open(in: URL(fileURLWithPath: settings.logDir))
        LogFiles.trace = settings.tracePath.map(URL.init(fileURLWithPath:))
        HelperLog.info("configured (service: \(service), client: \(client))")
        tmpDir = URL(fileURLWithPath: settings.tmpDir)
        let link = URL(fileURLWithPath: settings.helperLinkPath)
        if link != controlPath {
            controlServer?.stop()
            startControl(link)
            controlPath = link
        }
        if service {
            for service in services { await service.stopAndWait() }
            services.removeAll()
            await startServices(settings)
        }
        board.start()
        if client { await voice.restart() }
        await refreshProposals()
    }

    private var controlPath: URL?

    func applicationWillTerminate(_ notification: Notification) {
        HelperLog.info("helper quitting")
        // Nothing stays held, and apps get back the settings Groot changed.
        // A task in the background is cut off, and can be picked up again.
        for run in behind {
            run.process?.interrupt()
            background.end(run.id)
        }
        control.end()
        control.inSession = false
        browsersAhead.stop()
        voice.stop()
        board.stop()
        services.forEach { $0.stop() }
        controlServer?.stop()
    }

    /// The endpoint Groot's steps on this Mac arrive at, and Esc's part in them.
    private func startControl(_ linkPath: URL) {
        let control = control
        let background = background
        controlServer = ControlServer(linkPath: linkPath) { command in
            command["background"] as? Bool == true
                ? await background.handle(command) : await control.handle(command)
        }
        if controlServer == nil { problem("Groot can't act on this Mac: its control endpoint didn't start.") }
    }

    /// OCP first (when Groot reaches the model through it), then the service.
    private func startServices(_ settings: ClientSettings) async {
        let ocpServer = Groot.repo + "/.ocp/src/server.mjs"
        if let url = settings.ocpHealthUrl.flatMap(URL.init(string:)),
            FileManager.default.fileExists(atPath: ocpServer)
        {
            services.append(
                Supervised(
                    name: "Claude (OCP)", health: url,
                    command: ["/bin/bash", Groot.repo + "/deploy/ocp/start.sh"],
                    log: URL(fileURLWithPath: Groot.repo + "/.ocp/ocp.log")))
        }
        if settings.startService, let url = URL(string: settings.serviceHealthUrl) {
            services.append(
                Supervised(
                    name: "Groot service", health: url,
                    command: [Groot.repo + "/.venv/bin/groot", "serve"],
                    log: URL(fileURLWithPath: settings.logDir + "/serve.log")))
        }
        for service in services {
            await service.ensureRunning()
        }
    }

    // MARK: Hotkeys

    private func pressed(_ key: Hotkeys.Key) {
        switch key {
        // While a confirmation is on screen Groot is already listening for its
        // answer: holding the talk keys must not stop the task instead.
        case .talk, .talkScreen: if !armed, !control.isAsking { startListening(key) }
        case .session:
            guard !sessionKeyDown else { return }
            sessionKeyDown = true
            toggleSession()
        case .type: askTyped()
        case .todos: toggleTodos()
        case .board: board.toggle()
        case .buddy: buddy.toggle()
        case .escape: stopAnswer()
        }
    }

    private func startListening(_ key: Hotkeys.Key) {
        guard holding == nil else { return }
        guard voice.ready else { problem(voice.issue ?? "Voice is starting. Try again in a moment."); return }
        makeWay()
        voice.send("resume")
        holding = key
        pressedAt = Date()
        focus = FocusTarget.current()
        screenCapture = nil
        if key == .talkScreen, let pid = ScreenGrab.frontApp(), let tmpDir {
            screenCapture = Task { await ScreenGrab.capture(pid: pid, into: tmpDir) }
        }
        voice.send("hold_start")
    }

    private func released(_ key: Hotkeys.Key) {
        if key == .session { sessionKeyDown = false }
        guard key == holding else { return }
        let capture = screenCapture
        screenCapture = nil
        let tooShort = Date().timeIntervalSince(pressedAt) < Self.shortestHold
        Task {
            let screen = await capture?.value
            guard holding == key, voice.ready else { Self.discard(screen); return }
            holding = nil
            if tooShort || (key == .talkScreen && screen == nil) {
                Self.discard(screen)
                voice.send("hold_cancel")
                if !tooShort { problem("Groot couldn't see the window. Check Accessibility and Screen Recording.") }
                return
            }
            voiceScreen = screen
            voice.send("hold_end", screen.map { ["screen": $0.path] } ?? [:])
        }
    }

    private func toggleSession() {
        guard holding == nil else { return }
        guard voice.ready else { problem(voice.issue ?? "Voice is starting. Try again in a moment."); return }
        if armed, !typedBusy {
            stopAnswer()
        } else {
            makeWay()
            voice.send("resume")
        }
        voice.send("toggle")
    }

    @objc private func toggleSessionItem() { toggleSession() }

    private func finishVoice() {
        Self.discard(voiceScreen)
        voiceScreen = nil
        guard voiceAnswering else { return }
        voiceAnswering = false
        control.stop()
        control.end()
        hotkeys?.setEscape(false)
    }

    private func voiceEvent(_ event: VoiceEvent) {
        if let value = event.armed { armed = value }
        switch event.event {
        case "level":
            if !typedBusy { seedling.level = event.level ?? 0 }
        case "state":
            guard !typedBusy else { return }
            switch event.state {
            case "listening":
                if voiceAnswering { finishVoice() }
                setStatus(.listening)
            case "thinking":
                voiceAnswering = true
                hotkeys?.setEscape(true)
                setStatus(.thinking)
            case "working":
                // Armed: Groot acts while still listening, so no spinner.
                voiceAnswering = true
                hotkeys?.setEscape(true)
                setStatus(.listening)
            case "speaking":
                // Also without a question: how work in the background ended.
                voiceAnswering = true
                hotkeys?.setEscape(true)
                setStatus(.speaking)
            case "stopped": finishVoice(); setStatus(.stopped)
            case "error": finishVoice(); setStatus(.error)
            default: finishVoice(); setStatus(.idle)
            }
        case "heard":
            guard !typedBusy, voiceAnswering, let turn = event.turn else {
                voice.send("stop")
                return
            }
            if armed { focus = FocusTarget.current() }
            voiceQuestion = event.text ?? ""
            voiceGoesOn = false
            Task {
                // Not before the last question is off the Mac: none of its steps may
                // pass for one of this one's.
                await makingWay?.value
                guard voiceAnswering else { return }
                control.begin(saying: event.text ?? "", deliberate: event.overhearing == false)
                voice.send("proceed", ["turn": turn, "can_fill": focus != nil])
            }
        case "steer":
            // "Okay", "go on" and "then open…" take nothing back.
            guard voiceAnswering, !["filler", "resume", "queue"].contains(event.intent) else { return }
            control.steered(saying: event.text ?? "", deliberate: event.overhearing == false)
        case "reply":
            // Also when another question took its place: it runs only while it is followed.
            if let task = event.reply?.background { follow(task) }
            guard voiceAnswering, let reply = event.reply else { return }
            control.end()
            voiceGoesOn = reply.goesOn
            // Only beside the buddy: never worth a panel.
            if let reaction = reply.reaction { buddy.say(reaction) }
            if let text = reply.fill, let target = focus {
                Task {
                    let result = await fill(text, into: target)
                    if result != "Filled." { tell(result) }
                }
            }
            if let proposal = reply.proposals.first {
                panel.show(.review(proposal))
            } else {
                // Beside the buddy, never taking the keyboard from the app in front.
                tell(reply.answer, question: voiceQuestion)
            }
            Task { await refreshProposals() }
        case "finished":
            if let reply = event.reply { finished(reply, question: event.text ?? "") }
        case "notice":
            // Words that would have been said, with spoken responses off.
            if !typedBusy, let message = event.message { tell(message) }
        case "error":
            if !control.isAsking { tell(event.message ?? "Voice failed.") }
        default: break
        }
    }

    /// What went on in the background is done. It shows beside whatever the user does
    /// now and never takes the keyboard; the voice runtime says it when nobody is talking.
    private func finished(_ reply: Reply, question: String) {
        // Esc has nothing left to say about it.
        voiceGoesOn = false
        chime("Glass")
        Task {
            await refreshProposals()
            if reply.proposals.isEmpty {
                tell(reply.answer, question: question, heading: question)
                return
            }
            panel.whenFree { [weak self] in
                guard let self else { return }
                // Some may have been decided from the menu by now.
                let waiting = reply.proposals.filter { asked in self.proposals.contains { $0.id == asked.id } }
                let answer = Answer(question: question, text: reply.answer, note: nil, waiting: waiting)
                self.panel.show(.answer(answer), focus: false)
            }
        }
    }

    /// The user has something new to say while Groot works: what it does goes on in the
    /// background. Only a task on this Mac can't, and ends.
    private func makeWay() {
        // The runtime tells the service itself as it takes the next question.
        if voiceAnswering { finishVoice() }
        guard typedBusy else { return }
        typedTurn += 1
        typedBusy = false
        answering = nil
        control.stop()
        control.end()
        hotkeys?.setEscape(false)
        makingWay = Task {
            _ = await Groot.run(["ask", "--client", "helper", "--control", "--steer", "--make-way", "--", "stop"])
        }
    }

    /// Esc stops the pending answer and closes the guard for any further steps.
    private func stopAnswer() {
        if voiceAnswering {
            voice.send("stop")
            finishVoice()
            setStatus(.stopped)
            tell(voiceGoesOn ? "I’m still working on it in the background." : "Stopped.")
        }
        guard typedBusy else { return }
        control.stop()
        stopped = true
        answering?.interrupt()
        // Ending the CLI doesn't end the service's run: tell it to stop, or it
        // keeps the Mac and the next question waits behind it.
        Task { _ = await Groot.run(["ask", "--client", "helper", "--control", "--steer", "--", "stop"]) }
        hotkeys?.setEscape(false)
        setStatus(.stopped)
    }

    // MARK: Typed questions

    private func ask(_ question: String, screen: URL?, target: FocusTarget?, turn: Int) async {
        var args = ["ask", "--client", "helper", "--json", "--background"]
        if let screen { args += ["--screen", screen.path] }
        // Once it has made way, even before it is sent, it is asked without the Mac:
        // that belongs to the question after it.
        if turn == typedTurn {
            stopped = false
            setStatus(.thinking)
            args.append("--control")
            if target != nil { args.append("--fill") }
            hotkeys?.setEscape(true)
            control.begin(saying: question, deliberate: true)
        }
        let output = await Groot.run(
            args + ["--", question], started: { [weak self] process in
                if let self, self.typedTurn != turn { return }
                guard let self, self.typedBusy, !self.stopped else {
                    if process.isRunning { process.interrupt() }
                    return
                }
                self.answering = process
            })
        Self.discard(screen)
        let reply = try? JSONDecoder().decode(Reply.self, from: Data(output.stdout.utf8))
        guard turn == typedTurn else {
            // It made way for another question. Done all the same, its answer still counts.
            if let reply, reply.outcome == "ok" { finished(reply, question: question) }
            if let task = reply?.background { follow(task) }
            return
        }
        control.end()
        answering = nil
        hotkeys?.setEscape(false)
        if stopped {
            panel.hide()
            tell("Stopped.")
        } else if output.status == 0, let reply {
            if let task = reply.background { follow(task) }
            var filled: String?
            if let text = reply.fill, let target { filled = await fill(text, into: target) }
            setStatus(.idle)
            // The next question may be half typed by now.
            if !panel.isInUse { panel.model.draft = "" }
            let note = filled.map { $0 == "Filled." ? "Typed into the field you were in." : $0 }
            if reply.proposals.isEmpty {
                tell(reply.answer, question: question, note: note)
            } else {
                // Writes wait for the user's yes: they stay in the centre.
                let answer = Answer(question: question, text: reply.answer, note: note, waiting: reply.proposals)
                let focus = filled == nil && !control.didControl && !panel.isInUse
                panel.whenFree { [weak self] in self?.panel.show(.answer(answer), focus: focus) }
            }
        } else {
            problem("Groot couldn't answer. \(output.error)")
        }
        await refreshProposals()
    }

    // MARK: Tasks in the background

    /// Neither asking, answering nor listening: what a task in the background
    /// has to say can be shown.
    private var isQuiet: Bool { control.isIdle && !typedBusy && !voiceAnswering && holding == nil }

    /// Follows a task from here to its end. Its steps run only meanwhile
    /// (ControlBackground.swift), and it starts once it is followed.
    private func follow(_ task: Reply.BackgroundTask) {
        let run = BackgroundRun(id: task.id, title: task.title)
        behind.append(run)
        showProgress()
        Task {
            let output = await Groot.run(
                ["background", run.id], started: { run.process = $0 },
                line: { [weak self] line in self?.heard(line, of: run) })
            background.end(run.id)
            behind.removeAll { $0 === run }
            showProgress()
            await refreshProposals()
            if run.outcome == nil { HelperLog.warning("a background task ended without a result") }
            let outcome = run.outcome
                ?? "“\(run.title)” was cut off. \(output.status == 0 ? "" : output.error + " ")Say “continue the task” to go on."
            // Beside the buddy once nothing else of Groot's is on screen, however long that takes.
            while !isQuiet || panel.isVisible { try? await Task.sleep(for: .milliseconds(300)) }
            tell(outcome, question: run.title)
        }
    }

    private func heard(_ line: Data, of run: BackgroundRun) {
        guard let line = try? JSONDecoder().decode(BackgroundLine.self, from: line) else { return }
        if line.started == true {
            run.state = .working
            background.begin(run.id)
            browsersAhead.taskStarted()
        }
        if let paused = line.paused { run.state = paused ? .paused : .working }
        if let step = line.step { run.step = step }
        if let result = line.result { run.outcome = result.answer }
        if let error = line.error { run.outcome = "Groot couldn't finish “\(run.title)”. \(error)" }
        showProgress()
    }

    /// The menu bar says that something is being done, and what, on hover.
    private func showProgress() {
        statusItem.button?.toolTip = behind.first.map { "\($0.title): \($0.progress)" }
        showCounts()
    }

    private func showCounts() {
        let parts = [behind.isEmpty ? "" : "…", proposals.isEmpty ? "" : "\(proposals.count)"].filter { !$0.isEmpty }
        statusItem.button?.title = parts.isEmpty ? "" : " " + parts.joined(separator: " ")
        statusItem.length = parts.isEmpty ? NSStatusItem.squareLength : NSStatusItem.variableLength
    }

    @objc private func stopBackground(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String else { return }
        // The helper refuses its steps at once; the service then ends the task.
        background.stop(id)
        Task {
            let output = await Groot.run(["background", id, "--stop"])
            if output.status != 0 { problem("Groot couldn't stop that task. \(output.error)") }
        }
    }

    /// Types the answer's text into the field the user was in.
    private func fill(_ text: String, into target: FocusTarget) async -> String {
        let result = await Filler.perform(text, into: target)
        if result == "Filled." { control.filled(in: target.pid) }
        return result
    }

    private static func discard(_ file: URL?) {
        if let file { try? FileManager.default.removeItem(at: file) }
    }

    /// ⌥⇧Space: the panel, ready for a question; pressed again, it closes.
    private func askTyped() {
        let model = panel.model
        if panel.isVisible {
            if model.mode.hasField, !model.mode.isThinking {
                panel.hide()
                return
            }
        }
        // Noted before the panel takes the keyboard: which window, and which field.
        typedFront = ScreenGrab.frontApp()
        typedTarget = FocusTarget.current()
        model.frontApp = typedFront.flatMap { NSRunningApplication(processIdentifier: $0)?.localizedName }
        model.includeWindow = false
        model.draft = ""
        panel.show(.ask)
    }

    /// The panel's question, asked: it stays on screen while Groot thinks, but
    /// hands the keyboard back so a fill or a step lands in the app you were in.
    private func submitTyped(_ question: String, includeWindow: Bool) {
        guard holding == nil else { return }
        makeWay()
        typedBusy = true
        typedTurn += 1
        let turn = typedTurn
        voice.send("pause")
        if buddy.isEnabled {
            // The buddy by the cursor shows Groot working; the centre stays clear.
            panel.hide()
        } else {
            panel.show(.thinking(question), focus: false)
            panel.releaseFocus()
        }
        let front = typedFront
        let target = typedTarget
        Task {
            defer {
                if turn == typedTurn {
                    typedBusy = false
                    voice.send("resume")
                }
            }
            await makingWay?.value
            var screen: URL?
            if includeWindow {
                if turn == typedTurn { setStatus(.thinking) }
                guard let front, let tmpDir, let captured = await ScreenGrab.capture(pid: front, into: tmpDir) else {
                    problem("Groot couldn't see that window. Allow Accessibility and Screen Recording from Groot's menu.")
                    return
                }
                screen = captured
            }
            await ask(question, screen: screen, target: target, turn: turn)
        }
    }

    private func toggleTodos() {
        if panel.isVisible, case .todos = panel.model.mode {
            panel.hide()
            return
        }
        panel.show(.todos)
        Task { await panel.model.todos.refresh() }
    }

    /// Runs or rejects a reviewed write, exactly as it was shown. The panel is free for
    /// something else meanwhile; how it went is said once it is known.
    private func decide(_ proposal: Proposal, run: Bool) {
        panel.hide()
        Task {
            if run && proposal.isMadeTool {
                tell("Running it. I’ll show you what it returns.")
                await firstRun(proposal)
                return
            }
            let output = await Groot.run(run ? ["confirm", proposal.id, "--yes"] : ["reject", proposal.id])
            if output.status == 0 {
                let outcome = output.stdout.split(separator: "\n").last.map(String.init) ?? ""
                tell(outcome.isEmpty ? (run ? "Done." : "Rejected.") : outcome, title: run ? "Done" : "Rejected")
            } else {
                let title = run ? "Couldn't run it" : "Couldn't reject it"
                tell("\(title). \(output.error)", title: title, failed: true)
            }
            await refreshProposals()
        }
    }

    /// Saves a tool Groot made and shows all that its first run returned: that is
    /// the answer to what was asked.
    private func firstRun(_ proposal: Proposal) async {
        let output = await Groot.run(["confirm", proposal.id, "--json"])
        let outcome = try? JSONDecoder().decode(ActionOutcome.self, from: Data(output.stdout.utf8))
        if output.status == 0, let outcome {
            let failed = outcome.status != "executed"
            tell(outcome.output, title: failed ? "Couldn't run it" : MadeTool.words(proposal.arguments["name"]?.text ?? "Done"), failed: failed)
        } else {
            tell("Couldn't run it. \(output.error)", title: "Couldn't run it", failed: true)
        }
        await refreshProposals()
    }

    // MARK: Menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        menu.addItem(note(statusLine))
        for (tag, kind) in [Permissions.Kind.accessibility, .screenRecording].enumerated()
        where !Permissions.granted(kind) {
            let grant = item("Allow \(kind.name)…", #selector(grant(_:)))
            grant.tag = tag
            menu.addItem(grant)
        }
        if !behind.isEmpty {
            menu.addItem(.separator())
            menu.addItem(.sectionHeader(title: "In the Background"))
            for run in behind {
                menu.addItem(note(run.title))
                menu.addItem(note("    " + Controller.clip(run.progress, 60)))
                let stop = item("Stop “\(Controller.clip(run.title, 30))”", #selector(stopBackground(_:)))
                stop.representedObject = run.id
                menu.addItem(stop)
            }
        }
        if !proposals.isEmpty {
            menu.addItem(.separator())
            menu.addItem(.sectionHeader(title: "Waiting for Your OK"))
            for proposal in proposals {
                let item = item("\(proposal.title)…", #selector(review(_:)))
                item.representedObject = proposal.id
                menu.addItem(item)
            }
        }
        menu.addItem(.separator())
        menu.addItem(item("Ask Groot…", #selector(typeQuestion), hotkey: .type))
        menu.addItem(
            item(
                armed ? "Disarm Groot" : "Arm Groot", #selector(toggleSessionItem),
                hotkey: .session))
        menu.addItem(item("New Conversation", #selector(newConversation)))
        menu.addItem(item("Board", #selector(toggleBoard), hotkey: .board))
        menu.addItem(item("To-dos", #selector(showTodos), hotkey: .todos))
        menu.addItem(item("Tasks", #selector(showTasks)))
        menu.addItem(item("Changes in the Last Day", #selector(showHistory)))
        if let hotkeys {
            menu.addItem(.separator())
            menu.addItem(note("Hold \(hotkeys.label(.talk)) to talk"))
            menu.addItem(note("Hold \(hotkeys.label(.talkScreen)) to talk about your screen"))
            menu.addItem(note("Esc stops Groot"))
        }
        menu.addItem(.separator())
        let speech = item("Speak Responses", #selector(toggleSpeech))
        speech.state = VoiceOutput.isOn ? .on : .off
        menu.addItem(speech)
        let buddyItem = item("Show Buddy While Working", #selector(toggleBuddy), hotkey: .buddy)
        buddyItem.state = buddy.isEnabled ? .on : .off
        menu.addItem(buddyItem)
        let settings = item("Settings…", #selector(showSettings))
        settings.keyEquivalent = ","
        menu.addItem(settings)
        let logs = item("Logs…", #selector(showLogs))
        logs.keyEquivalent = "l"
        menu.addItem(logs)
        let login = item("Open at Login", #selector(toggleLogin))
        login.state = SMAppService.mainApp.status == .enabled ? .on : .off
        menu.addItem(login)
        let quit = item("Quit Groot", #selector(quit))
        quit.keyEquivalent = "q"
        menu.addItem(quit)
        Task { await refreshProposals() }
    }

    /// The menu's first line: ready, in a conversation, or what is wrong.
    private var statusLine: String {
        if let trouble = services.first(where: { $0.state != .running }) { return trouble.statusLine }
        if let issue = voice.issue { return issue }
        if !voice.ready { return "Starting voice…" }
        return armed ? (status == .idle ? "Armed · Waiting for the wake phrase" : "Groot is awake") : "Groot is ready"
    }

    /// A menu item; with `hotkey`, it shows that hotkey's real combination.
    private func item(_ title: String, _ action: Selector, hotkey: Hotkeys.Key? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        if let hotkey, let shortcut = hotkeys?.shortcuts[hotkey] {
            item.keyEquivalent = shortcut.key
            item.keyEquivalentModifierMask = shortcut.modifiers
        }
        return item
    }

    private func note(_ title: String) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.isEnabled = false
        return item
    }

    @objc private func typeQuestion() { askTyped() }
    @objc private func showTodos() { toggleTodos() }
    @objc private func toggleBoard() { board.toggle() }

    /// What Groot is doing, has queued and did last, with your corrections.
    @objc private func showTasks() { board.show(at: .today) }

    /// What Groot changed in the last day: reminders, to-dos, memory, fills and holds.
    @objc private func showHistory() { board.show(at: .changes) }

    /// The next question starts fresh instead of following up on the last answer.
    @objc private func newConversation() {
        Task {
            let output = await Groot.run(["new-conversation"])
            if output.status != 0 { problem(output.error) }
        }
    }
    @objc private func toggleBuddy() { buddy.toggle() }
    @objc private func toggleSpeech() { VoiceOutput.toggle() }

    @objc private func grant(_ sender: NSMenuItem) {
        Permissions.request(sender.tag == 0 ? .accessibility : .screenRecording)
    }

    @objc private func review(_ sender: NSMenuItem) {
        guard let id = sender.representedObject as? String,
            let proposal = proposals.first(where: { $0.id == id })
        else { return }
        panel.show(.review(proposal))
    }

    @objc private func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            problem("Could not change Open at Login: \(error.localizedDescription)")
        }
    }

    @objc private func showSettings() {
        if settingsWindow == nil {
            settingsWindow = SettingsWindow(
                apply: { [weak self] scope, name in
                    await self?.configure(service: scope != "client" || name == "service_url",
                                          client: scope != "service")
                },
                openBoard: { [weak self] place in self?.board.show(at: place) })
        }
        settingsWindow?.show()
    }

    /// Everything the service, voice, this helper and OCP have logged, as it happens.
    @objc private func showLogs() {
        if logsWindow == nil { logsWindow = LogsWindow() }
        logsWindow?.show()
    }

    @objc private func quit() { NSApp.terminate(nil) }

    private func refreshProposals() async {
        let output = await Groot.run(["actions", "--json"])
        guard output.status == 0, let data = output.stdout.data(using: .utf8) else { return }
        proposals = (try? JSONDecoder().decode([Proposal].self, from: data)) ?? []
        showCounts()
    }

    // MARK: Feedback

    /// The menu bar glyph, the buddy and the panel's seedling always show the same state.
    private func setStatus(_ state: BuddyState) {
        status = state
        seedling.state = state
        if state != .listening { seedling.level = 0 }
        buddy.update()
        statusItem.button?.image = Seedling.glyph(state)
        guard state == .error || state == .stopped else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
            MainActor.assumeIsolated {
                if self?.status == state { self?.setStatus(.idle) }
            }
        }
    }

    /// A typed question went wrong: said beside the buddy (or in the panel,
    /// under the question, when the buddy is off).
    private func problem(_ message: String) {
        HelperLog.error(message)
        setStatus(.error)
        chime("Basso")
        if buddy.say(message) {
            hideMessagePanel()
        } else {
            panel.whenFree { [weak self] in self?.panel.show(.problem(message)) }
        }
    }

    /// What Groot has to tell you goes beside the buddy and fades; the centre
    /// panel is only for what needs your yes. With the buddy off, the panel
    /// shows it instead (and fades it too).
    /// `heading` goes above it, for something the user isn't waiting for.
    private func tell(
        _ text: String, question: String = "", note: String? = nil, title: String? = nil, failed: Bool = false,
        heading: String? = nil
    ) {
        let shown = [text, note ?? ""].filter { !$0.isEmpty }.joined(separator: "\n")
        guard !shown.isEmpty else { return }
        if buddy.say([heading ?? "", shown].filter { !$0.isEmpty }.joined(separator: "\n")) {
            hideMessagePanel()
        } else {
            let mode: PanelMode =
                if let title {
                    .result(title: title, text: shown, failed: failed)
                } else {
                    .answer(Answer(question: question, text: text, note: note, waiting: []))
                }
            panel.whenFree { [weak self] in self?.panel.show(mode, focus: false) }
        }
    }

    /// Takes away a panel that only showed a question or a message, never one
    /// that waits for the user.
    private func hideMessagePanel() {
        if panel.isVisible, !panel.isInUse { panel.hide() }
    }

}

/// A task in the background, as far as the helper has heard.
@MainActor
private final class BackgroundRun {
    enum State { case waiting, working, paused }

    let id: String
    let title: String
    var state = State.waiting
    /// The latest thing it did.
    var step: String?
    /// How it ended, in words.
    var outcome: String?
    /// The command that follows it: ending it cuts the task off.
    var process: Process?

    init(id: String, title: String) {
        self.id = id
        self.title = title
    }

    var progress: String {
        switch state {
        case .waiting: "Waiting for its turn"
        case .working: step ?? "Working…"
        case .paused: "Paused" + (step.map { " after: \($0)" } ?? "")
        }
    }
}

// MARK: - Entry point

@main
enum Main {
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        let arguments = CommandLine.arguments
        if arguments.count >= 2, arguments[1] == "--self-test" {
            let fill = FillRules.selfTest()
            let control = ControlRules.selfTest()
            let confirm = SpokenAnswer.selfTest()
            let consent = Consent.selfTest()
            let input = ControlInputTests.run()
            let held = ControlHeldTests.run()
            let names = SpokenName.selfTest()
            let apps = AppNames.selfTest()
            let menus = MainActor.assumeIsolated { MenuNames.selfTest() }
            let outline = WindowOutline.selfTest()
            let covering = Covering.selfTest()
            let tab = BrowserTab.selfTest()
            let links = LinkRules.selfTest()
            let annotate = AnnotationTests.run()
            let review = ReviewCountdown.selfTest()
            let made = MadeTool.selfTest()
            let geometry = MainActor.assumeIsolated { GeometryTests.run() }
            let buddy = MainActor.assumeIsolated { BuddyTests.run() }
            let logs = LogParserTests.run()
            let board = MainActor.assumeIsolated { BoardTests.run() }
            Task { @MainActor in
                let moves = await WindowMove.selfTest()
                exit(moves && fill && control && confirm && consent && input && held && names && apps && menus && outline && covering && tab && links && annotate && review && made && geometry && logs && buddy && board ? 0 : 1)
            }
            dispatchMain()
        }
        if arguments.count >= 3, arguments[1] == "--check-background", let port = Int(arguments[2]) {
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            Task { @MainActor in exit(await BackgroundCheck.run(port: port) ? 0 : 1) }
            app.run()
        }
        if arguments.count >= 3, arguments[1] == "--listen" {
            Task {
                do {
                    try await listen(
                        locale: Locale(identifier: arguments[2]), wake: arguments.contains("--wake"),
                        dictation: arguments.contains("--dictation"))
                    exit(0)
                } catch {
                    speechLine("error", String(describing: error))
                    exit(1)
                }
            }
            dispatchMain()
        }
        if arguments.count >= 2, arguments[1] == "--mic" {
            do {
                try recordMicrophone(device: arguments.count > 2 ? arguments[2] : nil)
                exit(0)
            } catch {
                FileHandle.standardError.write(Data("\(error)\n".utf8))
                exit(1)
            }
        }
        if arguments.count >= 3, arguments[1] == "--transcribe" {
            let dictation = arguments.contains("--dictation")
            let locale = Locale(identifier: arguments.dropFirst(3).first { $0 != "--dictation" } ?? "en-IN")
            Task {
                let started = Date()
                do {
                    print(try await transcribe(file: arguments[2], locale: locale, dictation: dictation))
                    let seconds = String(format: "%.2fs\n", Date().timeIntervalSince(started))
                    FileHandle.standardError.write(Data(seconds.utf8))
                    exit(0)
                } catch {
                    FileHandle.standardError.write(Data("transcribe failed: \(error)\n".utf8))
                    exit(1)
                }
            }
            dispatchMain()
        }
        MainActor.assumeIsolated {
            let app = NSApplication.shared
            let delegate = App()
            app.delegate = delegate
            app.setActivationPolicy(.accessory)
            app.run()
        }
    }
}
