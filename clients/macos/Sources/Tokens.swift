// The tokens Groot used, on the board under Activity, as `groot tokens` counts them on
// this machine: a provider's own bill and limits may weigh them differently.
import SwiftUI

private struct TokenCounts: Decodable, Identifiable {
    let name: String
    let requests, fresh, cached, writes, output: Int
    var id: String { name }
    var total: Int { fresh + writes + cached + output }
    var hitRate: String {
        let input = total - output
        return input == 0 ? "—" : (Double(cached) / Double(input)).formatted(.percent.precision(.fractionLength(1)))
    }
}

private struct TokenReport: Decodable {
    let usage, preparation: TokenCounts
    let activity, models, daily: [TokenCounts]
    let questions, successful, successfulTokens, rounds, timed, images, measured, coldInput: Int
    let instant, instantOk, unreported: Int
}

@MainActor
final class TokensModel: ObservableObject {
    @Published var days = 7
    @Published fileprivate var report: TokenReport?
    @Published private(set) var problem = ""

    func reload() async {
        let asked = days
        let output = await Groot.run(["tokens", "--days", String(asked), "--json"])
        guard asked == days else { return }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard output.status == 0, let found = try? decoder.decode(TokenReport.self, from: Data(output.stdout.utf8))
        else { return problem = "Couldn't load the token counts. \(output.error)" }
        problem = ""
        report = found
    }
}

struct TokensView: View {
    @ObservedObject var model: TokensModel
    @State private var freshOnly = true
    @State private var hovered: String?

    var body: some View {
        LibraryList(problem: model.problem) {
            DaysPicker(first: "Today", days: $model.days)
            if let report = model.report {
                summary(report)
                trend(report.daily)
                breakdown("By activity", report.activity)
                breakdown("By model", report.models)
                metrics(report)
                LibraryNote("Counted on this Mac. Your provider's bill and limits may differ.")
            } else if model.problem.isEmpty {
                ProgressView().controlSize(.small)
            }
        }
        .onChange(of: model.days) {
            hovered = nil
            Task { await model.reload() }
        }
    }

    private func summary(_ report: TokenReport) -> some View {
        let u = report.usage
        return BoardSheet {
            VStack(spacing: 12) {
                HStack {
                    metric("Total tokens", u.total.formatted())
                    metric("Input cache hits", u.hitRate)
                    metric("Questions", report.questions.formatted())
                }
                Divider()
                HStack {
                    metric("Fresh input", u.fresh.formatted(), small: true)
                    metric("Cache reads", u.cached.formatted(), small: true)
                    metric("Cache writes", u.writes.formatted(), small: true)
                    metric("Output", u.output.formatted(), small: true)
                }
            }
        }
    }

    private func metric(_ title: String, _ value: String, small: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(Typeface.detail).foregroundStyle(.secondary)
            Text(value).font(Typeface.sized(small ? 15 : 24, .semibold, .rounded))
                .monospacedDigit().lineLimit(1).minimumScaleFactor(0.65)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    private func trend(_ days: [TokenCounts]) -> some View {
        let value: (TokenCounts) -> Int = { freshOnly ? $0.fresh : $0.total }
        let peak = max(1, days.map(value).max() ?? 0)
        let selected = days.first(where: { $0.name == hovered }) ?? days.last
        return BoardSheet {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Daily usage").font(Typeface.title)
                    Spacer()
                    Picker("Tokens", selection: $freshOnly) {
                        Text("Fresh input").tag(true)
                        Text("Total").tag(false)
                    }.labelsHidden().pickerStyle(.segmented).frame(width: 180)
                }
                if let selected {
                    Text("\(selected.name)   ·   \(value(selected).formatted()) tokens")
                        .font(Typeface.detail).monospacedDigit()
                }
                HStack(alignment: .bottom, spacing: 4) {
                    ForEach(days) { day in
                        let height = 88 * CGFloat(value(day)) / CGFloat(peak)
                        RoundedRectangle(cornerRadius: 3).fill(value(day) == 0 ? Palette.edge : Palette.accent)
                            .opacity(hovered == nil || hovered == day.name ? 1 : 0.5)
                            .frame(maxWidth: 52).frame(height: max(2, height))
                            .frame(maxWidth: .infinity, minHeight: 88, alignment: .bottom)
                            .contentShape(Rectangle())
                            .onHover { inside in hovered = inside ? day.name : nil }
                            .accessibilityLabel("\(day.name), \(value(day)) tokens")
                    }
                }
                HStack {
                    Text(days.first?.name ?? "")
                    Spacer()
                    if days.count > 1 { Text(days.last?.name ?? "") }
                }.foregroundStyle(.secondary).font(Typeface.key)
            }
        }
    }

    @ViewBuilder private func breakdown(_ label: String, _ rows: [TokenCounts]) -> some View {
        if !rows.isEmpty {
            BoardSheet {
                Grid(alignment: .trailing, horizontalSpacing: 12, verticalSpacing: 10) {
                    GridRow {
                        Text(label).font(Typeface.title).frame(maxWidth: .infinity, alignment: .leading)
                        Text("Requests")
                        Text("Fresh input")
                        Text("Total")
                    }
                    ForEach(rows) { row in
                        GridRow {
                            Text(row.name).frame(maxWidth: .infinity, alignment: .leading)
                            Text(row.requests.formatted())
                            Text(row.fresh.formatted()).foregroundStyle(Palette.accent)
                            Text(row.total.formatted())
                        }.help("Cache reads \(row.cached.formatted())  ·  Writes \(row.writes.formatted())  ·  Output \(row.output.formatted())")
                    }
                }.font(Typeface.detail).monospacedDigit()
            }
        }
    }

    private func metrics(_ r: TokenReport) -> some View {
        BoardSheet {
            VStack(alignment: .leading, spacing: 9) {
                Text("Efficiency").font(Typeface.title)
                LabeledContent("Tokens per successful question", value: r.successful == 0 ? "—" : (r.successfulTokens / r.successful).formatted())
                LabeledContent("Model rounds per question (\(r.timed) measured)", value: r.timed == 0 ? "—" :
                    (Double(r.rounds) / Double(r.timed)).formatted(.number.precision(.fractionLength(2))))
                LabeledContent("Instant commands completed", value: "\(r.instantOk) of \(r.instant)")
                LabeledContent("Images added to model context", value: r.measured == 0 ? "—" : r.images.formatted())
                LabeledContent("Images per measured question", value: r.measured == 0 ? "—" :
                    (Double(r.images) / Double(r.measured)).formatted(.number.precision(.fractionLength(2))))
                LabeledContent("Cold start input tokens", value: r.measured == 0 ? "—" : r.coldInput.formatted())
                Text("Image and cold start counts cover \(r.measured) of \(r.questions) questions.")
                    .foregroundStyle(.secondary)
                Divider()
                LabeledContent("Preparation · separate from totals", value: "\(r.preparation.requests) calls")
                Text("\(r.preparation.total.formatted()) reported tokens · \(r.unreported) calls without usage data")
                    .foregroundStyle(.secondary)
            }.font(Typeface.detail).monospacedDigit()
        }
    }
}
