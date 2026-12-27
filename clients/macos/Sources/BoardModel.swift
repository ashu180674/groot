// What is on Groot's board, and how the helper hears of it: `groot board --watch`
// prints it as JSON, now and on every change. The service decides what a card holds
// and has already drawn it as plain blocks; nothing here can run or load anything.
import SwiftUI

/// One part of a card. A kind this helper doesn't know yet is skipped.
enum BoardBlock: Decodable, Equatable {
    case heading(String, level: Int)
    case text(String, quote: Bool)
    case list([ListItem])
    case table(TableData)
    case code(String)
    case rule
    case stats([Stat])
    case chart(ChartData)
    case timeline([Moment])
    case flow(FlowData)
    case sketch(SketchData)
    case unknown

    struct ListItem: Decodable, Equatable {
        let text: String
        let depth: Int
        let done: Bool?
        let number: Int?
    }

    struct TableData: Decodable, Equatable {
        let columns: [String]
        let rows: [[String]]
        /// Which columns hold only numbers.
        let numbers: [Bool]
        /// Rows the service left out.
        let more: Int
    }

    struct Stat: Decodable, Equatable { let label, value, note: String }

    struct Moment: Decodable, Equatable { let when, what, note: String }

    struct ChartData: Decodable, Equatable {
        struct Series: Decodable, Equatable {
            let name: String
            let values: [Double?]
        }

        let style: String
        let labels: [String]
        let series: [Series]
        let before, after: String
    }

    struct FlowData: Decodable, Equatable {
        struct Node: Decodable, Equatable {
            let text: String
            let layer, slot: Int
        }

        struct Edge: Decodable, Equatable {
            let start, end: Int
            let text: String
        }

        let nodes: [Node]
        let edges: [Edge]
    }

    struct SketchData: Decodable, Equatable {
        struct Shape: Decodable, Equatable {
            let form, ink, text: String
            let at: [Double]
        }

        let width, height: Double
        let shapes: [Shape]
    }

    private enum Key: String, CodingKey { case kind, text, level, quote, items }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: Key.self)
        switch try values.decode(String.self, forKey: .kind) {
        case "heading": self = .heading(try values.decode(String.self, forKey: .text), level: try values.decode(Int.self, forKey: .level))
        case "text": self = .text(try values.decode(String.self, forKey: .text), quote: try values.decode(Bool.self, forKey: .quote))
        case "list": self = .list(try values.decode([ListItem].self, forKey: .items))
        case "table": self = .table(try TableData(from: decoder))
        case "code": self = .code(try values.decode(String.self, forKey: .text))
        case "rule": self = .rule
        case "stats": self = .stats(try values.decode([Stat].self, forKey: .items))
        case "chart": self = .chart(try ChartData(from: decoder))
        case "timeline": self = .timeline(try values.decode([Moment].self, forKey: .items))
        case "flow": self = .flow(try FlowData(from: decoder))
        case "sketch": self = .sketch(try SketchData(from: decoder))
        default: self = .unknown
        }
    }
}

struct BoardCard: Decodable, Identifiable, Equatable {
    let id, title, changed: String
    var kept: Bool
    let wide: Bool
    let blocks: [BoardBlock]
    /// The tool a live card asks, in words; empty when Groot wrote the card itself.
    let source: String
    let readAt: String?
    /// Why it couldn't be read the last time.
    let problem: String

    var isLive: Bool { !source.isEmpty }

    enum CodingKeys: String, CodingKey {
        case id, title, changed, kept, wide, blocks, source, problem
        case readAt = "read_at"
    }

    /// "Todos: list todos · 09:14".
    var origin: String {
        let words = source.prefix(1).uppercased() + source.dropFirst()
        guard let readAt, let date = ISODate.parse(readAt) else { return words }
        return "\(words) · \(BoardCard.moment(date))"
    }

    /// The time alone today, with the day before that.
    static func moment(_ date: Date) -> String {
        let time = date.formatted(.dateTime.hour().minute())
        return Calendar.current.isDateInToday(date) ? time : "\(date.formatted(.dateTime.day().month(.abbreviated))), \(time)"
    }
}

struct BoardContents: Decodable {
    /// The last time you had Groot open or close the board.
    struct Window: Decodable, Equatable {
        let id: String
        let open: Bool
    }

    let cards: [BoardCard]
    let window: Window?
}

/// The running `groot board --watch`, started again when it ends.
@MainActor
final class BoardLink {
    private var process: Process?
    private var retry: Task<Void, Never>?
    var receive: ((BoardContents) -> Void)?

    func start() {
        guard process == nil else { return }
        let child = Process()
        child.executableURL = URL(fileURLWithPath: Groot.repo + "/.venv/bin/groot")
        child.arguments = ["board", "--watch"]
        child.currentDirectoryURL = URL(fileURLWithPath: Groot.repo)
        child.standardInput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice
        let lines = Pipe()
        child.standardOutput = lines
        do {
            try child.run()
        } catch {
            HelperLog.warning("the board can't be watched: \(error.localizedDescription)")
            return
        }
        process = child
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var buffer = Data()
            while case let chunk = lines.fileHandleForReading.availableData, !chunk.isEmpty {
                buffer.append(chunk)
                while let end = buffer.firstIndex(of: 10) {
                    let line = buffer[..<end]
                    buffer.removeSubrange(...end)
                    // An empty line only says that it still runs.
                    guard let contents = try? JSONDecoder().decode(BoardContents.self, from: line) else { continue }
                    DispatchQueue.main.async {
                        guard let self, self.process === child else { return }
                        self.receive?(contents)
                    }
                }
            }
            child.waitUntilExit()
            DispatchQueue.main.async {
                guard let self, self.process === child else { return }
                HelperLog.warning("watching the board ended with status \(child.terminationStatus)")
                self.process = nil
                self.retry = Task {
                    try? await Task.sleep(for: .seconds(5))
                    if !Task.isCancelled { self.start() }
                }
            }
        }
    }

    func stop() {
        retry?.cancel()
        let child = process
        process = nil
        child?.terminate()
    }
}

/// The board's tabs: what Groot draws, and what there is to look through at any time.
enum BoardSection: String, CaseIterable, Identifiable {
    case board, today, notebook, tools, activity

    var id: String { rawValue }
    var title: String { rawValue.prefix(1).uppercased() + rawValue.dropFirst() }

    /// In place of its name on a narrow board.
    var symbol: String {
        switch self {
        case .board: "scribble.variable"
        case .today: "checklist"
        case .notebook: "book.closed"
        case .tools: "wrench.and.screwdriver"
        case .activity: "clock.arrow.circlepath"
        }
    }
}

/// A place on the board that something else in the helper leads to.
enum BoardPlace { case today, notebook, aboutYou, tools, changes }

/// Something to say yes to before it happens: opening an address, deleting for good.
struct BoardQuestion {
    let title, text, yes: String
    /// Nothing brings it back.
    var isFinal = false
    let act: () -> Void
}

@MainActor
final class BoardModel: ObservableObject {
    @Published private(set) var cards: [BoardCard] = []
    @Published private(set) var loaded = false
    @Published var section = BoardSection.board {
        didSet {
            guard section != oldValue else { return }
            question = nil
            look()
        }
    }
    /// What Groot drew last, ringed for a moment.
    @Published private(set) var fresh: String?
    /// What you took off a moment ago, still shown with Undo.
    @Published private(set) var removed: [BoardCard] = []
    @Published private(set) var problem = ""
    @Published var question: BoardQuestion?

    let today: TodayModel
    let notebook = NotebookModel()
    let tools = MadeToolsModel()
    let activity = ActivityModel()

    /// Groot drew something.
    var drew: () -> Void = {}
    /// You asked Groot to open the board, or to close it.
    var turned: (_ open: Bool) -> Void = { _ in }

    /// When each card was last changed. Nil until the first answer, which is no news.
    private var known: [String: String]?
    private var lastTurned: String?
    /// What you put back yourself: seeing it again is not Groot's doing.
    private var putBack: Set<String> = []
    private var looking: Task<Void, Never>?
    private static let undoSeconds = 6.0
    private static let freshSeconds = 2.5
    private static let refreshSeconds = 60.0
    private var isVisible = false

    init(todos: TodoModel) { today = TodayModel(todos: todos) }

    func receive(_ contents: BoardContents) {
        let news = Self.news(in: contents.cards, since: known).filter { !putBack.contains($0) }
        putBack.subtract(contents.cards.map(\.id))
        let window = contents.window.flatMap { known == nil || $0.id == lastTurned ? nil : $0 }
        lastTurned = contents.window?.id
        known = Dictionary(uniqueKeysWithValues: contents.cards.map { ($0.id, $0.changed) })
        withAnimation(Self.motion) { cards = contents.cards }
        loaded = true
        if let first = news.first {
            section = .board
            ring(first)
            drew()
        }
        if let window {
            if window.open { section = .board }
            turned(window.open)
        }
    }

    /// The cards that are new or drawn again, the last changed first. A live card that
    /// was only read again is neither.
    nonisolated static func news(in cards: [BoardCard], since known: [String: String]?) -> [String] {
        guard let known else { return [] }
        return cards.filter { known[$0.id] != $0.changed }.sorted { $0.changed > $1.changed }.map(\.id)
    }

    static var motion: Animation? {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? nil : .spring(duration: 0.4, bounce: 0.15)
    }

    func turn(to place: BoardPlace) {
        switch place {
        case .today: section = .today
        case .notebook, .aboutYou:
            notebook.back()
            notebook.showsYou = place == .aboutYou
            section = .notebook
        case .tools: section = .tools
        case .changes:
            activity.kind = .changes
            section = .activity
        }
    }

    func appear(_ isVisible: Bool) {
        self.isVisible = isVisible
        if !isVisible { question = nil }
        look()
    }

    /// Groot has just finished something, which may have changed what a list shows.
    /// The cards hear of that by themselves.
    func catchUp() {
        if section != .board { look() }
    }

    /// Reads what is on screen, and again now and then where it changes by itself.
    private func look() {
        looking?.cancel()
        looking = !isVisible ? nil : Task { [weak self] in
            while !Task.isCancelled {
                await self?.read()
                guard let section = self?.section, [.board, .today].contains(section) else { return }
                try? await Task.sleep(for: .seconds(Self.refreshSeconds))
            }
        }
    }

    private func read() async {
        switch section {
        case .board: if cards.contains(where: \.isLive) { _ = await Groot.run(["board", "refresh"]) }
        case .today: await today.reload()
        case .notebook: await notebook.reload()
        case .tools: await tools.reload()
        case .activity: await activity.reload()
        }
    }

    func keep(_ card: BoardCard) {
        guard let place = cards.firstIndex(where: { $0.id == card.id }) else { return }
        cards[place].kept.toggle()
        change([card.kept ? "let-go" : "keep", card.id])
    }

    func refresh(_ card: BoardCard) { change(["refresh", card.id]) }

    func remove(_ card: BoardCard) {
        takeOff([card])
        change(["remove", card.id])
    }

    /// Everything that isn't kept.
    func clear() {
        takeOff(cards.filter { !$0.kept })
        change(["clear"])
    }

    func undoRemove() {
        let back = removed
        removed = []
        putBack = Set(back.map(\.id))
        Task { for card in back { await run(["restore", card.id]) } }
    }

    private func takeOff(_ cards: [BoardCard]) {
        guard !cards.isEmpty else { return }
        let ids = Set(cards.map(\.id))
        withAnimation(Self.motion) {
            self.cards.removeAll { ids.contains($0.id) }
            removed = cards
        }
        Task {
            try? await Task.sleep(for: .seconds(Self.undoSeconds))
            if removed.map(\.id) == cards.map(\.id) { withAnimation(Self.motion) { removed = [] } }
        }
    }

    private func change(_ arguments: [String]) {
        Task { await run(arguments) }
    }

    private func run(_ arguments: [String]) async {
        let output = await Groot.run(["board"] + arguments)
        problem = output.status == 0 ? "" : output.error
    }

    private func ring(_ id: String) {
        fresh = id
        Task {
            try? await Task.sleep(for: .seconds(Self.freshSeconds))
            if fresh == id { withAnimation { fresh = nil } }
        }
    }
}
