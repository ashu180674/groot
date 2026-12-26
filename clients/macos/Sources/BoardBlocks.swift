// How each part of a card is drawn: text, lists, tables, numbers, charts, timelines,
// flows and sketches. Plain data in, a picture out. Words may be other people's, so
// nothing here loads a picture or opens a link by itself.
import Charts
import SwiftUI

struct BoardBlocksView: View {
    let blocks: [BoardBlock]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                switch block {
                case .heading(let text, let level):
                    Text(Self.inline(text)).font(level == 1 ? Typeface.lead : Typeface.title)
                case .text(let text, let quote):
                    if quote { QuoteView(text: text) } else { WordsView(text: text) }
                case .list(let items): ListBlockView(items: items)
                case .table(let table): TableBlockView(table: table)
                case .code(let text): ScriptView(script: text)
                case .rule: Divider()
                case .stats(let stats): StatsBlockView(stats: stats)
                case .chart(let chart): ChartBlockView(chart: chart)
                case .timeline(let moments): TimelineBlockView(moments: moments)
                case .flow(let flow): FlowBlockView(flow: flow)
                case .sketch(let sketch): SketchBlockView(sketch: sketch)
                case .unknown: EmptyView()
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Bold, italics, code and links within a line. Only an https link stays one.
    nonisolated static func inline(_ text: String) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        guard var read = try? AttributedString(markdown: text, options: options) else { return AttributedString(text) }
        for run in read.runs {
            if let link = run.link, link.scheme?.lowercased() != "https" { read[run.range].link = nil }
        }
        return read
    }
}

private struct WordsView: View {
    let text: String

    var body: some View {
        Text(BoardBlocksView.inline(text))
            .font(Typeface.body)
            .lineSpacing(2)
            .tint(Palette.accent)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }
}

private struct QuoteView: View {
    let text: String

    var body: some View {
        WordsView(text: text)
            .foregroundStyle(.secondary)
            .padding(.leading, 12)
            .overlay(alignment: .leading) { Capsule().fill(Palette.accent.opacity(0.5)).frame(width: 3) }
    }
}

private struct ListBlockView: View {
    let items: [BoardBlock.ListItem]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    mark(item).frame(minWidth: 14, alignment: .trailing)
                    WordsView(text: item.text)
                        .foregroundStyle(item.done == true ? Color.secondary : Color.primary)
                        .strikethrough(item.done == true)
                }
                .padding(.leading, CGFloat(item.depth) * 18)
            }
        }
    }

    @ViewBuilder private func mark(_ item: BoardBlock.ListItem) -> some View {
        if let done = item.done {
            Image(systemName: done ? "checkmark.circle.fill" : "circle")
                .font(Typeface.detail)
                .foregroundStyle(done ? Palette.accent : Color.secondary)
                .accessibilityLabel(done ? "Done" : "Not done")
        } else if let number = item.number {
            Text("\(number).").font(Typeface.body).monospacedDigit().foregroundStyle(.secondary)
        } else {
            Text("•").font(Typeface.body).foregroundStyle(Palette.accent)
        }
    }
}

struct TableBlockView: View {
    let table: BoardBlock.TableData
    @State private var showsAll = false
    /// What a card shows at first of a long one.
    private static let firstRows = 12
    private static let fade: CGFloat = 28

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // On one line each when they fit, wrapped when there are few columns, and
            // scrolled sideways when there are many.
            ViewThatFits(in: .horizontal) {
                grid(widest: nil)
                if table.columns.count <= 5 {
                    let least = CGFloat(table.columns.count) * TextSize.scaled(80)
                    grid(widest: .infinity).frame(minWidth: least, idealWidth: least, maxWidth: .infinity)
                }
                ScrollView(.horizontal) { grid(widest: 240).padding(.bottom, 8).padding(.trailing, Self.fade) }
                    // Fading out, it shows that there is more to the side.
                    .mask {
                        HStack(spacing: 0) {
                            Rectangle()
                            LinearGradient(colors: [.black, .clear], startPoint: .leading, endPoint: .trailing).frame(width: Self.fade)
                        }
                    }
            }
            if !showsAll && table.rows.count > Self.firstRows {
                Button("Show all \(table.rows.count)") { showsAll = true }
                    .buttonStyle(.plain)
                    .font(Typeface.button)
                    .foregroundStyle(Palette.accent)
            }
            if table.more > 0, showsAll || table.rows.count <= Self.firstRows {
                Text("and \(table.more) more").font(Typeface.detail).foregroundStyle(.secondary)
            }
        }
    }

    private var rows: [[String]] { showsAll ? table.rows : Array(table.rows.prefix(Self.firstRows)) }

    private func grid(widest: CGFloat?) -> some View {
        Grid(alignment: .topLeading, horizontalSpacing: 16, verticalSpacing: 7) {
            GridRow {
                ForEach(Array(table.columns.enumerated()), id: \.offset) { index, name in
                    cell(name, index, widest: widest)
                        .font(Typeface.key)
                        .foregroundStyle(.secondary)
                        .gridColumnAlignment(isNumber(index) ? .trailing : .leading)
                }
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                Divider().gridCellUnsizedAxes(.horizontal)
                GridRow {
                    ForEach(Array(row.enumerated()), id: \.offset) { index, value in
                        cell(value, index, widest: widest).font(Typeface.detail).monospacedDigit()
                    }
                }
            }
        }
        .textSelection(.enabled)
    }

    @ViewBuilder private func cell(_ text: String, _ index: Int, widest: CGFloat?) -> some View {
        let words = Text(BoardBlocksView.inline(text)).tint(Palette.accent)
        if let widest, !isNumber(index) {
            words
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: widest, alignment: .leading)
        } else {
            // The first words take what room is left, so a table is as wide as its card.
            words.lineLimit(1).fixedSize()
                .frame(maxWidth: widest == nil && index == table.numbers.firstIndex(of: false) ? .infinity : nil, alignment: .leading)
        }
    }

    private func isNumber(_ index: Int) -> Bool { index < table.numbers.count && table.numbers[index] }
}

private struct StatsBlockView: View {
    let stats: [BoardBlock.Stat]

    var body: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: TextSize.scaled(116)), spacing: 16, alignment: .topLeading)], alignment: .leading, spacing: 14) {
            ForEach(Array(stats.enumerated()), id: \.offset) { _, stat in
                VStack(alignment: .leading, spacing: 1) {
                    if !stat.label.isEmpty {
                        Text(stat.label).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(2)
                    }
                    Text(stat.value)
                        .font(Typeface.sized(stat.value.count > 10 ? 17 : 26, .semibold, .rounded))
                        .lineLimit(2)
                        .minimumScaleFactor(0.6)
                        .textSelection(.enabled)
                    if !stat.note.isEmpty {
                        Text(stat.note).font(Typeface.detail).foregroundStyle(.secondary)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}

private struct TimelineBlockView: View {
    let moments: [BoardBlock.Moment]

    var body: some View {
        Grid(alignment: .topLeading, horizontalSpacing: 12, verticalSpacing: 0) {
            ForEach(Array(moments.enumerated()), id: \.offset) { index, moment in
                GridRow {
                    Text(moment.when)
                        .font(Typeface.detail)
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                        .gridColumnAlignment(.trailing)
                        .padding(.top, 1)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(BoardBlocksView.inline(moment.what)).font(Typeface.body)
                        if !moment.note.isEmpty {
                            Text(BoardBlocksView.inline(moment.note)).font(Typeface.detail).foregroundStyle(.secondary)
                        }
                    }
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 18)
                    .padding(.bottom, index == moments.count - 1 ? 0 : 14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .overlay(alignment: .topLeading) { rail(isLast: index == moments.count - 1) }
                }
            }
        }
        .textSelection(.enabled)
    }

    private func rail(isLast: Bool) -> some View {
        ZStack(alignment: .top) {
            if !isLast { Rectangle().fill(Palette.edge).frame(width: 1.5).padding(.top, 8) }
            Circle().fill(Palette.accent).frame(width: 8, height: 8).padding(.top, TextSize.scaled(5))
        }
        .frame(width: 8)
        .accessibilityHidden(true)
    }
}

// MARK: - Charts

/// The colours of a chart's series, always in this order. Checked together for colour
/// blindness and contrast, in light and in dark; the numbers are there too, one click
/// away, for whoever can't tell them apart.
enum ChartInk {
    static let series: [Color] = [
        Palette.adaptive(light: 0x2F7A3D, dark: 0x4FA83F),
        Palette.adaptive(light: 0x257DE0, dark: 0x338CED),
        Palette.adaptive(light: 0xF47230, dark: 0xE76624),
        Palette.adaptive(light: 0x6A4CE2, dark: 0x9887EF),
        Palette.adaptive(light: 0xF2A600, dark: 0xD28E05),
        Palette.adaptive(light: 0xEE7FAC, dark: 0xE24D8B),
    ]
}

struct ChartBlockView: View {
    let chart: BoardBlock.ChartData
    /// The place in `labels` under the pointer.
    @State private var picked: String?
    @State private var asNumbers = false

    private struct Point: Identifiable {
        let place: Int
        let series: String
        let value: Double
        var id: String { "\(series)-\(place)" }
        /// Two labels may read the same, so points are told apart by their place.
        var x: String { String(place) }
    }

    enum Form { case columns, rows, lines, ring }

    /// Long names are read in rows, and more slices than there are colours too.
    nonisolated static func form(_ chart: BoardBlock.ChartData) -> Form {
        let longest = chart.labels.map(\.count).max() ?? 0
        switch chart.style {
        case "line", "area": return .lines
        case "pie": return chart.labels.count <= 6 ? .ring : .rows
        default:
            let readsBetter = chart.labels.count * longest > 48 && chart.labels.count <= 20
            return chart.series.count == 1 && readsBetter ? .rows : .columns
        }
    }

    private var form: Form { Self.form(chart) }
    private var names: [String] { chart.series.map(\.name) }

    private var points: [Point] {
        chart.series.flatMap { series in
            series.values.enumerated().compactMap { place, value in
                value.map { Point(place: place, series: series.name, value: $0) }
            }
        }
    }

    /// Every number is written beside its mark, so no axis is needed.
    private var isLabelled: Bool {
        form == .rows || (form == .columns && chart.series.count == 1 && chart.labels.count <= 8)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                if names.count > 1, form != .ring { legend }
                Spacer(minLength: 0)
                Button { asNumbers.toggle() } label: {
                    Image(systemName: asNumbers ? "chart.bar" : "tablecells")
                        .font(Typeface.key)
                        .foregroundStyle(.secondary)
                        .padding(3)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(asNumbers ? "Show the chart" : "Show the numbers")
            }
            .frame(minHeight: 0)
            if asNumbers {
                TableBlockView(table: numbers)
            } else {
                switch form {
                case .columns: columns
                case .rows: rows
                case .lines: lines
                case .ring: ring
                }
            }
        }
    }

    private var legend: some View {
        WrapLayout(spacing: 12) {
            ForEach(Array(names.enumerated()), id: \.offset) { index, name in
                HStack(spacing: 5) {
                    Circle().fill(ChartInk.series[index]).frame(width: 8, height: 8)
                    Text(name).font(Typeface.detail).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var numbers: BoardBlock.TableData {
        let named = names.count > 1 || !(names.first ?? "").isEmpty
        return BoardBlock.TableData(
            columns: [""] + (named ? names : ["Value"]),
            rows: chart.labels.enumerated().map { place, label in
                [label] + chart.series.map { $0.values[place].map(written) ?? "" }
            },
            numbers: [false] + chart.series.map { _ in true }, more: 0)
    }

    private var columns: some View {
        framed(
            Chart {
                ForEach(points) { point in
                    BarMark(
                        x: .value("Label", point.x), y: .value("Value", point.value),
                        width: chart.series.count == 1 ? .fixed(barWidth) : .automatic)
                    .clipShape(UnevenRoundedRectangle(
                        topLeadingRadius: point.value < 0 ? 0 : 4, bottomLeadingRadius: point.value < 0 ? 4 : 0,
                        bottomTrailingRadius: point.value < 0 ? 4 : 0, topTrailingRadius: point.value < 0 ? 0 : 4))
                    .foregroundStyle(by: .value("Series", point.series))
                    .position(by: .value("Series", point.series), axis: .horizontal, span: .ratio(0.72))
                    .opacity(picked == nil || picked == point.x ? 1 : 0.45)
                    .annotation(position: point.value < 0 ? .bottom : .top, spacing: 3) {
                        if isLabelled { Text(written(point.value)).font(Typeface.key).foregroundStyle(.secondary) }
                    }
                }
                pointer
            })
    }

    /// Never wider than reads as a bar.
    private var barWidth: CGFloat { min(26, max(2, 300 / CGFloat(chart.labels.count))) }

    private var lines: some View {
        framed(
            Chart {
                ForEach(points) { point in
                    if chart.style == "area" || chart.series.count == 1 {
                        AreaMark(
                            x: .value("Label", point.x), yStart: .value("From", floor), yEnd: .value("Value", point.value),
                            series: .value("Series", point.series))
                        .foregroundStyle(by: .value("Series", point.series))
                        .opacity(0.12)
                    }
                    LineMark(
                        x: .value("Label", point.x), y: .value("Value", point.value),
                        series: .value("Series", point.series))
                    .foregroundStyle(by: .value("Series", point.series))
                    .lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                }
                ForEach(points.filter { $0.x == picked ?? String(chart.labels.count - 1) }) { point in
                    PointMark(x: .value("Label", point.x), y: .value("Value", point.value))
                        .foregroundStyle(by: .value("Series", point.series))
                        .symbolSize(56)
                }
                pointer
            }
            .chartYScale(domain: domain))
    }

    /// What a line is measured from: zero for an area, else just below its lowest point,
    /// so a price that hardly moves still shows its shape.
    private var floor: Double { domain.lowerBound }

    private var domain: ClosedRange<Double> {
        let values = points.map(\.value)
        guard let low = values.min(), let high = values.max() else { return 0...1 }
        let room = high > low ? (high - low) * 0.12 : max(abs(high) * 0.1, 1)
        if chart.style == "area" || (low >= 0 && low < (high - low)) { return min(0, low)...(high + room) }
        return (low - room)...(high + room)
    }

    @ChartContentBuilder private var pointer: some ChartContent {
        if let picked, let place = Int(picked), chart.labels.indices.contains(place) {
            RuleMark(x: .value("Label", picked))
                .foregroundStyle(Palette.edge)
                .lineStyle(StrokeStyle(lineWidth: 1))
                .annotation(
                    position: .top, spacing: 4,
                    overflowResolution: AnnotationOverflowResolution(x: .fit(to: .chart), y: .fit(to: .chart))
                ) { callout(place) }
        }
    }

    private func callout(_ place: Int) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(chart.labels[place]).font(Typeface.key).foregroundStyle(.secondary)
            ForEach(Array(chart.series.enumerated()), id: \.offset) { index, series in
                if let value = series.values[place] {
                    HStack(spacing: 5) {
                        if names.count > 1 { Circle().fill(ChartInk.series[index]).frame(width: 6, height: 6) }
                        Text(written(value)).font(Typeface.button).monospacedDigit()
                    }
                }
            }
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Palette.sheet).shadow(color: .black.opacity(0.18), radius: 6, y: 2))
    }

    private func framed(_ chart: some View) -> some View {
        chart
            .chartForegroundStyleScale(domain: names, range: Array(ChartInk.series.prefix(names.count)))
            .chartLegend(.hidden)
            .chartXSelection(value: $picked)
            .chartXScale(domain: self.chart.labels.indices.map(String.init))
            .chartXAxis {
                AxisMarks(values: ticks) { mark in
                    AxisValueLabel(centered: true, collisionResolution: .greedy) {
                        if let place = mark.as(String.self).flatMap(Int.init), self.chart.labels.indices.contains(place) {
                            Text(self.chart.labels[place]).font(Typeface.key).lineLimit(1)
                        }
                    }
                }
            }
            .chartYAxis {
                AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { mark in
                    AxisGridLine(stroke: StrokeStyle(lineWidth: 1)).foregroundStyle(Palette.edge)
                    AxisValueLabel {
                        if let value = mark.as(Double.self) { Text(short(value)).font(Typeface.key) }
                    }
                }
            }
            .chartYAxis(isLabelled ? .hidden : .automatic)
            .frame(height: TextSize.scaled(190))
    }

    /// The labels there is room for: the first, and then every so many.
    private var ticks: [String] {
        let longest = chart.labels.map(\.count).max() ?? 1
        let fit = max(2, 56 / max(4, longest + 1))
        let step = max(1, Int((Double(chart.labels.count) / Double(fit)).rounded(.up)))
        return stride(from: 0, to: chart.labels.count, by: step).map(String.init)
    }

    /// One bar a row, its name before it and its number after it.
    private var rows: some View {
        let values = chart.series.first?.values ?? []
        let most = values.compactMap { $0.map(abs) }.max() ?? 0
        return Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 7) {
            ForEach(Array(chart.labels.enumerated()), id: \.offset) { place, label in
                GridRow {
                    Text(label).font(Typeface.detail).lineLimit(2).frame(maxWidth: 150, alignment: .leading).fixedSize(horizontal: false, vertical: true)
                    GeometryReader { space in
                        let share = most > 0 ? abs(values[place] ?? 0) / most : 0
                        UnevenRoundedRectangle(bottomTrailingRadius: 4, topTrailingRadius: 4)
                            .fill(ChartInk.series[0])
                            .frame(width: max(values[place] == nil ? 0 : 2, space.size.width * share), height: 14)
                            .frame(maxHeight: .infinity)
                    }
                    .frame(minWidth: 60, minHeight: 16)
                    Text(values[place].map(written) ?? "–")
                        .font(Typeface.detail)
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                        .gridColumnAlignment(.trailing)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private var ring: some View {
        let values = (chart.series.first?.values ?? []).map { $0 ?? 0 }
        let total = values.reduce(0, +)
        return HStack(spacing: 20) {
            Chart(Array(values.enumerated()), id: \.offset) { index, value in
                SectorMark(angle: .value("Value", value), innerRadius: .ratio(0.62), angularInset: 1.2)
                    .cornerRadius(3)
                    .foregroundStyle(ChartInk.series[index])
            }
            .frame(width: TextSize.scaled(130), height: TextSize.scaled(130))
            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 6) {
                ForEach(Array(values.enumerated()), id: \.offset) { index, value in
                    GridRow {
                        HStack(spacing: 6) {
                            Circle().fill(ChartInk.series[index]).frame(width: 8, height: 8)
                            Text(chart.labels[index]).lineLimit(2)
                        }
                        Text(written(value)).monospacedDigit().foregroundStyle(.secondary).gridColumnAlignment(.trailing)
                        Text((total > 0 ? value / total : 0).formatted(.percent.precision(.fractionLength(0))))
                            .monospacedDigit()
                            .foregroundStyle(.secondary)
                            .gridColumnAlignment(.trailing)
                    }
                }
            }
            .font(Typeface.detail)
        }
    }

    private func written(_ value: Double) -> String {
        unit(value, abs(value).formatted(.number.precision(.fractionLength(0...2))))
    }

    /// For an axis: 20K, not 20,000.
    private func short(_ value: Double) -> String {
        abs(value) >= 10_000 ? unit(value, abs(value).formatted(.number.notation(.compactName))) : written(value)
    }

    private func unit(_ value: Double, _ number: String) -> String {
        (value < 0 ? "−" : "") + chart.before + number + chart.after
    }
}

// MARK: - Drawings

private struct FlowBlockView: View {
    let flow: BoardBlock.FlowData

    private static let nodeHeight: CGFloat = 40
    private nonisolated static let layerGap: CGFloat = 40
    private nonisolated static let slotGap: CGFloat = 12
    private nonisolated static let widestNode: CGFloat = 168
    private static let slimmestNode: CGFloat = 92
    /// How far from the boxes the first arrow keeps that goes round them.
    private static let clearance: CGFloat = 16
    private static let widestWords: CGFloat = 110

    private let detours: [FlowDetour?]
    init(flow: BoardBlock.FlowData) {
        self.flow = flow
        detours = FlowDetour.all(in: flow)
    }

    private var layers: Int { (flow.nodes.map(\.layer).max() ?? 0) + 1 }
    private var busiest: Int { Dictionary(grouping: flow.nodes, by: \.layer).values.map(\.count).max() ?? 1 }
    private var nodeHeight: CGFloat { TextSize.scaled(Self.nodeHeight) }
    private var height: CGFloat { CGFloat(layers) * nodeHeight + CGFloat(layers - 1) * Self.layerGap }
    private var least: CGFloat {
        CGFloat(busiest) * (TextSize.scaled(Self.slimmestNode) + Self.slotGap) - Self.slotGap + aside(isRight: false) + aside(isRight: true)
    }

    /// Half of the longest words on an arrow that goes round.
    private var words: CGFloat {
        let longest = zip(flow.edges, detours).filter { $1 != nil }.map(\.0.text.count).max() ?? 0
        return longest == 0 ? 0 : min(Self.widestWords, CGFloat(longest) * TextSize.scaled(6) + 8) / 2
    }

    /// From one such arrow to the next, so that neither runs through the other's words.
    private var lane: CGFloat { max(12, words + 6) }

    /// The room they need at one side.
    private func aside(isRight: Bool) -> CGFloat {
        guard let last = detours.compactMap({ $0 }).filter({ $0.isRight == isRight }).map(\.lane).max() else { return 0 }
        return Self.clearance + CGFloat(last) * lane + max(6, words)
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            drawing.frame(minWidth: least)
            ScrollView(.horizontal) { drawing.frame(width: least).padding(.bottom, 8) }
        }
    }

    private var drawing: some View {
        GeometryReader { space in
            let boxes = Self.boxes(flow.nodes, width: space.size.width - aside(isRight: false) - aside(isRight: true), nodeHeight: nodeHeight)
                .map { $0.offsetBy(dx: aside(isRight: false), dy: 0) }
            let lines = zip(flow.edges, detours).map { line(from: boxes[$0.start], to: boxes[$0.end], detour: $1, among: boxes) }
            ZStack {
                Canvas { context, _ in
                    for line in lines {
                        context.stroke(line.curve, with: .color(.secondary.opacity(0.7)), style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
                        context.fill(Arrow.head(at: line.tip, pointing: line.angle), with: .color(.secondary))
                    }
                }
                ForEach(Array(flow.nodes.enumerated()), id: \.offset) { index, node in
                    Text(node.text)
                        .font(Typeface.sized(12, .medium, .rounded))
                        .multilineTextAlignment(.center)
                        .lineLimit(2)
                        .minimumScaleFactor(0.75)
                        .padding(.horizontal, 8)
                        .frame(width: boxes[index].width, height: boxes[index].height)
                        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.accent.opacity(0.12)))
                        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.sheet))
                        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Palette.accent.opacity(0.55), lineWidth: 1))
                        .position(x: boxes[index].midX, y: boxes[index].midY)
                }
                ForEach(Array(flow.edges.enumerated()), id: \.offset) { index, edge in
                    if !edge.text.isEmpty {
                        Text(edge.text)
                            .font(Typeface.key)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .padding(.horizontal, 4)
                            .background(Palette.sheet)
                            .frame(maxWidth: Self.widestWords)
                            .position(lines[index].middle)
                    }
                }
            }
        }
        .frame(height: height)
        .accessibilityElement(children: .combine)
    }

    /// Each layer a row, its boxes side by side in the middle.
    nonisolated static func boxes(_ nodes: [BoardBlock.FlowData.Node], width: CGFloat, nodeHeight: CGFloat) -> [CGRect] {
        let counts = Dictionary(grouping: nodes, by: \.layer).mapValues(\.count)
        let busiest = CGFloat(counts.values.max() ?? 1)
        let side = min(widestNode, (width - slotGap * (busiest - 1)) / busiest)
        return nodes.map { node in
            let step = side + slotGap
            let row = CGFloat(counts[node.layer] ?? 1) * step - slotGap
            return CGRect(
                x: (width - row) / 2 + CGFloat(node.slot) * step, y: CGFloat(node.layer) * (nodeHeight + layerGap),
                width: side, height: nodeHeight)
        }
    }

    private struct Line {
        let curve: Path
        let tip, middle: CGPoint
        let angle: Double
    }

    private func line(from start: CGRect, to end: CGRect, detour: FlowDetour?, among boxes: [CGRect]) -> Line {
        var curve = Path()
        guard let detour else {
            let a = CGPoint(x: start.midX, y: start.maxY), b = CGPoint(x: end.midX, y: end.minY - 2)
            let bend = (b.y - a.y) * 0.5
            curve.move(to: a)
            curve.addCurve(to: b, control1: CGPoint(x: a.x, y: a.y + bend), control2: CGPoint(x: b.x, y: b.y - bend))
            return Line(curve: curve, tip: b, middle: CGPoint(x: (a.x + b.x) / 2, y: (a.y + b.y) / 2), angle: .pi / 2)
        }
        let whole = boxes.reduce(CGRect.null) { $0.union($1) }
        let out = Self.clearance + CGFloat(detour.lane) * lane
        let reach = detour.isRight ? whole.maxX + out : whole.minX - out
        let apart: CGFloat = start == end ? 9 : 0
        let a = CGPoint(x: detour.isRight ? start.maxX : start.minX, y: start.midY - apart)
        let b = CGPoint(x: detour.isRight ? end.maxX + 2 : end.minX - 2, y: end.midY + apart)
        let round = min(10, abs(b.y - a.y) / 2)
        curve.move(to: a)
        curve.addArc(tangent1End: CGPoint(x: reach, y: a.y), tangent2End: CGPoint(x: reach, y: b.y), radius: round)
        curve.addArc(tangent1End: CGPoint(x: reach, y: b.y), tangent2End: b, radius: round)
        curve.addLine(to: b)
        return Line(curve: curve, tip: b, middle: CGPoint(x: reach, y: (a.y + b.y) / 2), angle: detour.isRight ? .pi : 0)
    }
}

/// How an arrow goes that doesn't lead straight down to the next layer: back up, or past
/// a layer between. It goes round the side its boxes are on, in a lane of its own.
struct FlowDetour: Equatable {
    let isRight: Bool
    /// Counted from the boxes out.
    let lane: Int

    /// One for each arrow of a flow; nil: straight down.
    static func all(in flow: BoardBlock.FlowData) -> [FlowDetour?] {
        let counts = Dictionary(grouping: flow.nodes, by: \.layer).mapValues(\.count)
        func lean(_ node: BoardBlock.FlowData.Node) -> Double { Double(node.slot) - Double((counts[node.layer] ?? 1) - 1) / 2 }
        var found = [FlowDetour?](repeating: nil, count: flow.edges.count)
        var taken: [Bool: [[ClosedRange<Int>]]] = [:]
        let spans = flow.edges.map { edge in
            let start = flow.nodes[edge.start].layer, end = flow.nodes[edge.end].layer
            return min(start, end)...max(start, end)
        }
        // The shortest closest to the boxes, so that they cross the least.
        for index in flow.edges.indices.sorted(by: { (spans[$0].count, $0) < (spans[$1].count, $1) }) {
            let start = flow.nodes[flow.edges[index].start], end = flow.nodes[flow.edges[index].end]
            guard end.layer != start.layer + 1 else { continue }
            let side = lean(start) + lean(end)
            let isRight = side == 0 ? end.layer <= start.layer : side > 0
            var lanes = taken[isRight] ?? []
            let lane = lanes.firstIndex { $0.allSatisfy { !$0.overlaps(spans[index]) } } ?? lanes.count
            if lane == lanes.count { lanes.append([]) }
            lanes[lane].append(spans[index])
            taken[isRight] = lanes
            found[index] = FlowDetour(isRight: isRight, lane: lane)
        }
        return found
    }
}

private enum Arrow {
    static func head(at tip: CGPoint, pointing angle: Double, size: CGFloat = 7) -> Path {
        Path { path in
            path.move(to: tip)
            for side in [-0.5, 0.5] {
                path.addLine(to: CGPoint(x: tip.x - size * cos(angle + side), y: tip.y - size * sin(angle + side)))
            }
            path.closeSubpath()
        }
    }
}

private struct SketchBlockView: View {
    let sketch: BoardBlock.SketchData
    private static let tallest: CGFloat = 460

    var body: some View {
        GeometryReader { space in
            let scale = space.size.width / sketch.width
            ZStack(alignment: .topLeading) {
                Canvas { context, _ in
                    for shape in sketch.shapes { draw(shape, scale, in: context) }
                }
                ForEach(Array(sketch.shapes.enumerated()), id: \.offset) { _, shape in
                    if !shape.text.isEmpty { words(shape, scale) }
                }
            }
        }
        .aspectRatio(sketch.width / sketch.height, contentMode: .fit)
        .frame(maxHeight: Self.tallest)
        .accessibilityElement(children: .combine)
    }

    private func draw(_ shape: BoardBlock.SketchData.Shape, _ scale: CGFloat, in context: GraphicsContext) {
        let ink = Self.ink(shape.ink)
        let at = shape.at.map { CGFloat($0) * scale }
        let stroke = StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)
        switch shape.form {
        case "box" where at.count == 4:
            let box = Path(roundedRect: CGRect(x: at[0], y: at[1], width: at[2], height: at[3]), cornerRadius: 6)
            context.fill(box, with: .color(ink.opacity(0.1)))
            context.stroke(box, with: .color(ink), style: stroke)
        case "circle" where at.count == 3:
            let circle = Path(ellipseIn: CGRect(x: at[0] - at[2], y: at[1] - at[2], width: at[2] * 2, height: at[2] * 2))
            context.fill(circle, with: .color(ink.opacity(0.1)))
            context.stroke(circle, with: .color(ink), style: stroke)
        case "line" where at.count >= 4, "arrow" where at.count >= 4:
            let points = stride(from: 0, to: at.count - 1, by: 2).map { CGPoint(x: at[$0], y: at[$0 + 1]) }
            context.stroke(Path { $0.addLines(points) }, with: .color(ink), style: stroke)
            if shape.form == "arrow", let tip = points.last, let before = points.dropLast().last {
                let angle = atan2(tip.y - before.y, tip.x - before.x)
                context.fill(Arrow.head(at: tip, pointing: angle, size: 11), with: .color(ink))
            }
        default: break
        }
    }

    @ViewBuilder private func words(_ shape: BoardBlock.SketchData.Shape, _ scale: CGFloat) -> some View {
        let at = shape.at.map { CGFloat($0) * scale }
        let text = Text(shape.text).font(Typeface.sized(12, .medium, .rounded))
        switch shape.form {
        case "box" where at.count == 4:
            text.multilineTextAlignment(.center).minimumScaleFactor(0.6)
                .frame(width: max(0, at[2] - 8), height: max(0, at[3] - 4))
                .position(x: at[0] + at[2] / 2, y: at[1] + at[3] / 2)
        case "circle" where at.count == 3:
            text.multilineTextAlignment(.center).minimumScaleFactor(0.6)
                .frame(width: at[2] * 1.6, height: at[2] * 1.6)
                .position(x: at[0], y: at[1])
        case "text" where at.count == 2:
            text.foregroundStyle(shape.ink == "ink" ? Color.primary : Self.ink(shape.ink)).fixedSize()
                .frame(height: 0)
                .offset(x: at[0], y: at[1])
        default:
            if at.count >= 4 {
                text.foregroundStyle(.secondary).fixedSize()
                    .padding(.horizontal, 3)
                    .background(Palette.sheet)
                    .position(x: (at[0] + at[at.count - 2]) / 2, y: (at[1] + at[at.count - 1]) / 2 - 10)
            }
        }
    }

    private static func ink(_ name: String) -> Color {
        switch name {
        case "green": Palette.accent
        case "yellow": Palette.waiting
        case "red": Palette.problem
        case "blue": ChartInk.series[1]
        case "gray": .secondary
        default: .primary
        }
    }
}

/// Left to right, and on to the next line when there is no more room.
struct WrapLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let places = arranged(subviews, width: proposal.width ?? .infinity)
        return CGSize(width: places.map(\.maxX).max() ?? 0, height: places.map(\.maxY).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, place) in zip(subviews, arranged(subviews, width: bounds.width)) {
            view.place(at: CGPoint(x: bounds.minX + place.minX, y: bounds.minY + place.minY), proposal: .unspecified)
        }
    }

    private func arranged(_ subviews: Subviews, width: CGFloat) -> [CGRect] {
        var x: CGFloat = 0, y: CGFloat = 0, row: CGFloat = 0
        return subviews.map { view in
            let size = view.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width {
                x = 0
                y += row + spacing / 2
                row = 0
            }
            defer {
                x += size.width + spacing
                row = max(row, size.height)
            }
            return CGRect(origin: CGPoint(x: x, y: y), size: size)
        }
    }
}
