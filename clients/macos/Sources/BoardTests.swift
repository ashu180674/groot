// The board's own checks, run with --self-test: that every kind of block the service
// sends is understood, what counts as news, where things are put, and what the tabs
// beside the drawings say and lead to.
import SwiftUI

enum BoardTests {
    @MainActor static func run() -> Bool {
        // Arrange
        let sent = """
            {"revision": "a-1", "cards": [{"id": "c1", "title": "All", "kept": false, "wide": true, "changed": "2026-01-05T09:00:00.000+05:30",
            "source": "todos: list todos", "read_at": null, "problem": "", "blocks": [
            {"kind": "heading", "text": "Week", "level": 2}, {"kind": "text", "text": "Hi", "quote": false},
            {"kind": "list", "items": [{"text": "One", "depth": 0, "done": true, "number": null}]},
            {"kind": "table", "columns": ["A"], "rows": [["1"]], "numbers": [true], "more": 0},
            {"kind": "code", "text": "x = 1", "language": ""}, {"kind": "rule"},
            {"kind": "stats", "items": [{"label": "Sales", "value": "4", "note": ""}]},
            {"kind": "chart", "style": "bar", "labels": ["Mon"], "series": [{"name": "Tea", "values": [null]}], "before": "", "after": ""},
            {"kind": "timeline", "items": [{"when": "09:30", "what": "Standup", "note": ""}]},
            {"kind": "flow", "nodes": [{"text": "Ask", "layer": 0, "slot": 0}], "edges": [{"start": 0, "end": 0, "text": ""}]},
            {"kind": "sketch", "width": 100, "height": 60, "shapes": [{"form": "box", "ink": "green", "at": [5, 5, 30, 20], "text": ""}]},
            {"kind": "hologram", "beams": 3}]}]}
            """
        let run = """
            {"id": "s1", "at": "2026-01-05T09:00:00+05:30", "tool": "run made tool", "question": "", "failed": false,
            "arguments": {"name": "exchange_rate"}, "blocks": []}
            """
        let screen = NSRect(x: 0, y: 0, width: 1440, height: 860)
        let mine = NSRect(x: 40, y: 60, width: 700, height: 500)
        func bars(_ labels: [String], style: String = "bar") -> BoardBlock.ChartData {
            .init(style: style, labels: labels, series: [.init(name: "", values: labels.map { _ in 1 })], before: "", after: "")
        }
        let model = BoardModel(todos: TodoModel())
        let reminders = ReminderModel()
        let stretch = Reminder(id: "r1", text: "Stretch", at: "Mon 05 Jan 2026 11:00", repeats: "every weekday at 11:00", until: "2026-01-30")
        let today = Calendar.current.startOfDay(for: .now)
        let stamp = ISO8601DateFormatter()
        func change(_ what: String, _ date: Date) -> HistoryEntry {
            HistoryEntry(at: stamp.string(from: date), what: what, detail: "", confirmed: false, failed: nil)
        }
        let listed = DateFormatter()
        listed.locale = Locale(identifier: "en_US_POSIX")
        listed.dateFormat = "EEE dd MMM yyyy '18:00'"
        // Report, Reproduce, Fix, then Test beside Help, then Release.
        let places = [(0, 0), (1, 0), (2, 0), (3, 0), (3, 1), (4, 0)]
        let arrows = [(0, 1), (3, 2), (0, 5), (4, 1)]
        let flow = BoardBlock.FlowData(
            nodes: places.map { .init(text: "", layer: $0.0, slot: $0.1) }, edges: arrows.map { .init(start: $0.0, end: $0.1, text: "") })

        // Act
        let card = (try? JSONDecoder().decode(BoardContents.self, from: Data(sent.utf8)))?.cards.first
        let output = try? JSONDecoder().decode(ToolOutput.self, from: Data(run.utf8))
        let first = card.map { BoardModel.news(in: [$0], since: nil) }
        let drawn = card.map { BoardModel.news(in: [$0], since: [:]) }
        let again = card.map { BoardModel.news(in: [$0], since: [$0.id: $0.changed]) }
        let narrow = BoardLayout.places(width: 400, wide: [false, false]) { _, _ in 100 }
        let broad = BoardLayout.places(width: 700, wide: [false, false, true, false]) { index, _ in index == 0 ? 200 : 100 }
        let corner = Board.place(nil, in: screen)
        let moved = Board.place(NSRect(x: 3000, y: 60, width: 700, height: 500), in: screen)
        let detours = FlowDetour.all(in: flow)
        let links = BoardBlocksView.inline("[a](https://a.example) [b](file:///etc) [c](x-apple:run)").runs.compactMap(\.link)
        reminders.takeOff("r1") {}
        let struck = reminders.leaving
        reminders.undo("r1")
        model.question = BoardQuestion(title: "", text: "", yes: "") {}
        model.turn(to: .aboutYou)
        let you = (model.section, model.notebook.showsYou, model.question == nil)
        model.turn(to: .notebook)
        let spaces = (model.section, model.notebook.showsYou)
        model.turn(to: .changes)
        let asked = BoardModel(todos: TodoModel())
        var turns: [Bool] = []
        var opened: BoardSection?
        asked.turned = { open in
            turns.append(open)
            if open { opened = asked.section }
        }
        asked.section = .activity
        // One from before the helper started, one to open, the same again, one to close.
        for (id, open) in [("a", true), ("b", true), ("b", true), ("c", false)] {
            asked.receive(BoardContents(cards: [], window: .init(id: id, open: open)))
        }
        let days = HistoryDay.all(in: [change("First", today.addingTimeInterval(-3600)), change("Second", today.addingTimeInterval(1)), change("Third", today.addingTimeInterval(2))])
            .map { $0.entries.map(\.what) }

        // Assert
        let checks = [
            ("every kind of block is understood", card?.blocks.count == 12 && card?.blocks.firstIndex(of: .unknown) == 11),
            ("the first answer is no news", first == []),
            ("a new card is news", drawn == ["c1"]),
            ("a card that was only read again is not", again == []),
            ("a narrow board has one column", narrow.map(\.minX) == [0, 0] && narrow[1].minY == 112),
            ("the next card goes under the shortest column", broad[1].minX > 0 && broad[1].minY == 0),
            ("a wide card goes under both", broad[2].width == 700 && broad[2].minY == 212 && broad[3].minY == 324),
            ("the board starts at the right edge", corner.maxX == screen.maxX - 14 && screen.contains(corner)),
            ("it opens where you left it", Board.place(mine, in: screen) == mine),
            ("and on this screen when that one is gone", screen.contains(moved) && moved.size == mine.size),
            ("it opens and closes once for each time you ask, also when empty", turns == [true, false]),
            ("and opens at the drawings", opened == .board),
            ("long names are read in rows", ChartBlockView.form(bars(["Groceries and home", "Eating out", "Travel by train"])) == .rows),
            ("short ones in columns", ChartBlockView.form(bars(["Mon", "Tue"])) == .columns),
            ("too many slices become rows", ChartBlockView.form(bars((1...7).map(String.init), style: "pie")) == .rows),
            ("an arrow to the next box goes straight", detours[0] == nil),
            ("one that leads back goes round its own side", detours[3] == FlowDetour(isRight: true, lane: 0)),
            ("two on one side keep apart", detours[1] == FlowDetour(isRight: false, lane: 0) && detours[2]?.lane == (detours[2]?.isRight == false ? 1 : 0)),
            ("only an https link can be clicked", links.map(\.absoluteString) == ["https://a.example"]),
            ("a made tool's output is known by its name", output?.madeTool == "exchange_rate"),
            ("what you take off is struck through until Undo", struck == ["r1"] && reminders.leaving.isEmpty),
            ("a reminder says how it repeats and until when", stretch.rhythm?.hasPrefix("Every weekday at 11:00, until ") == true),
            ("a time today is said so", ListedMoment.words(listed.string(from: .now)) == "Today, 18:00"),
            ("a time it can't read stays as it came", ListedMoment.words("soon") == "soon"),
            ("Privacy leads to what Groot knows about you", you == (.notebook, true, true)),
            ("and to the workspaces", spaces == (.notebook, false)),
            ("the menu leads to what changed", model.section == .activity && model.activity.kind == .changes),
            ("changes are read by day, the newest first", days == [["Third", "Second"], ["First"]]),
        ]
        for (name, ok) in checks { print("\(ok ? "ok  " : "FAIL") board: \(name)") }
        return checks.allSatisfy { $0.1 }
    }
}
