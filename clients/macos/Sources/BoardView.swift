// The board's look: a sheet of glass with a faint dot grid, and on it either the
// cards Groot drew or one of the things to look through (BoardLibrary.swift).
import SwiftUI

struct BoardView: View {
    @ObservedObject var model: BoardModel
    @ObservedObject var seedling: SeedlingModel
    let close: () -> Void
    @AppStorage(Board.opensKey) private var opensItself = true

    var body: some View {
        VStack(spacing: 0) {
            header
            content.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(DotGrid())
        .overlay(alignment: .bottom) { notice.padding(14) }
        .overlay(RoundedRectangle(cornerRadius: Metrics.panelRadius, style: .continuous).strokeBorder(Palette.edge))
        .clipShape(RoundedRectangle(cornerRadius: Metrics.panelRadius, style: .continuous))
        // Whoever wrote a card, a click shows where it leads first.
        .environment(\.openURL, OpenURLAction { url in
            model.link = url
            return .handled
        })
    }

    private var header: some View {
        HStack(spacing: 10) {
            BoardSeedling(model: seedling)
            HStack(spacing: 2) {
                ForEach(BoardSection.allCases) { section in
                    let isShown = model.section == section
                    Button { model.section = section } label: {
                        Text(section.title)
                            .font(Typeface.button)
                            .foregroundStyle(isShown ? Color.primary : Color.secondary)
                            .padding(.horizontal, 10)
                            .frame(height: TextSize.scaled(26))
                            .background(Capsule().fill(isShown ? Palette.wash : .clear))
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(isShown ? .isSelected : [])
                }
            }
            Spacer(minLength: 0)
            Menu {
                Toggle("Open When Groot Draws", isOn: $opensItself)
                Button("Clear What You Don't Keep") { model.clear() }.disabled(!model.cards.contains { !$0.kept })
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 10, weight: .bold))
                    .frame(width: 22, height: 22)
                    .foregroundStyle(.secondary)
                    .background(Circle().fill(Palette.wash))
                    .contentShape(Circle())
            }
            .menuStyle(.button)
            .buttonStyle(.plain)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("More")
            IconButton(symbol: "xmark", help: "Put the board away", action: close)
        }
        .padding(.horizontal, 14)
        .frame(height: TextSize.scaled(50))
        .contentShape(Rectangle())
        .gesture(WindowDragGesture())
    }

    @ViewBuilder private var content: some View {
        switch model.section {
        case .board: cards
        case .notebook: NotebookView(model: model.notebook)
        case .tools: ToolsView(model: model.tools, outputs: model.outputs)
        case .outputs: OutputsView(model: model.outputs)
        }
    }

    @ViewBuilder private var cards: some View {
        if model.cards.isEmpty {
            EmptyNote(
                symbol: "scribble.variable", title: "Nothing on the board",
                text: "Ask Groot to show you something: “Put my week on the board”, “Chart what I spent” or “Draw how that works”.")
            .opacity(model.loaded ? 1 : 0)
        } else {
            ScrollViewReader { reader in
                ScrollView {
                    BoardLayout {
                        ForEach(model.cards) { card in
                            BoardCardView(card: card, isFresh: model.fresh == card.id, model: model)
                                .layoutValue(key: BoardLayout.IsWide.self, value: card.wide)
                                .transition(.scale(scale: 0.94).combined(with: .opacity))
                                .id(card.id)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.bottom, 14)
                }
                .scrollBounceBehavior(.basedOnSize)
                .onChange(of: model.fresh) { _, fresh in
                    if let fresh { withAnimation(BoardModel.motion) { reader.scrollTo(fresh, anchor: .top) } }
                }
            }
        }
    }

    /// One thing at a time at the foot of the board: a link to open, or what just happened.
    @ViewBuilder private var notice: some View {
        if let link = model.link {
            Notice {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Open this address in your browser?").font(Typeface.button)
                    Text(link.absoluteString)
                        .font(Typeface.code)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Spacer()
                        Button("Cancel") { model.link = nil }.buttonStyle(.secondary)
                        Button("Open") {
                            NSWorkspace.shared.open(link)
                            model.link = nil
                        }
                        .buttonStyle(.primary)
                    }
                }
            }
        } else if !model.problem.isEmpty {
            Notice { Label(model.problem, systemImage: "exclamationmark.circle").font(Typeface.detail).foregroundStyle(Palette.problem) }
        } else if !model.removed.isEmpty {
            Notice {
                HStack {
                    Text(model.removed.count == 1 ? "Took off “\(model.removed[0].title)”." : "Took off \(model.removed.count) cards.")
                        .font(Typeface.detail)
                        .lineLimit(1)
                    Spacer()
                    Button("Undo") { model.undoRemove() }
                        .buttonStyle(.plain)
                        .font(Typeface.button)
                        .foregroundStyle(Palette.accent)
                }
            }
        }
    }
}

private struct Notice<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        content
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous)
                    .fill(Palette.sheet)
                    .shadow(color: .black.opacity(0.2), radius: 10, y: 3)
            )
            .transition(.opacity)
    }
}

/// Still while Groot has nothing to do: the board can be open all day.
private struct BoardSeedling: View {
    @ObservedObject var model: SeedlingModel
    private static let size: CGFloat = 28

    var body: some View {
        if model.state == .idle {
            Seedling(state: .idle, t: 0)
                .scaleEffect(Self.size / Seedling.size)
                .frame(width: Self.size, height: Self.size)
        } else {
            SeedlingView(model: model, size: Self.size)
        }
    }
}

private struct DotGrid: View {
    private static let step: CGFloat = 20

    var body: some View {
        Canvas { context, size in
            var dots = Path()
            for x in stride(from: Self.step / 2, to: size.width, by: Self.step) {
                for y in stride(from: Self.step / 2, to: size.height, by: Self.step) {
                    dots.addEllipse(in: CGRect(x: x - 0.75, y: y - 0.75, width: 1.5, height: 1.5))
                }
            }
            context.fill(dots, with: .color(Palette.edge))
        }
        .accessibilityHidden(true)
    }
}

/// Said in the middle of an empty section.
struct EmptyNote: View {
    let symbol, title, text: String

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: symbol).font(.system(size: 26, weight: .light)).foregroundStyle(Palette.accent)
            Text(title).font(Typeface.title)
            Text(text)
                .font(Typeface.detail)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: 280)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.bottom, 40)
    }
}

/// The sheet everything to read on the board lies on.
struct BoardSheet<Content: View>: View {
    var isFresh = false
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10) { content }
            .padding(16)
            .onSheet(isFresh: isFresh)
    }
}

extension View {
    func onSheet(isFresh: Bool = false) -> some View {
        frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Palette.sheet))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(isFresh ? Palette.accent : Palette.edge, lineWidth: isFresh ? 2 : 1)
            )
    }
}

private struct BoardCardView: View {
    let card: BoardCard
    let isFresh: Bool
    @ObservedObject var model: BoardModel
    @State private var isUnderPointer = false

    var body: some View {
        BoardSheet(isFresh: isFresh) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(card.title).font(Typeface.title).fixedSize(horizontal: false, vertical: true)
                    if card.isLive {
                        Label(card.origin, systemImage: "dot.radiowaves.left.and.right")
                            .font(Typeface.key)
                            .foregroundStyle(.secondary)
                            .help("Groot reads this again while the board is open")
                    }
                }
                Spacer(minLength: 0)
                HStack(spacing: 4) {
                    if card.isLive { IconButton(symbol: "arrow.clockwise", help: "Read it again") { model.refresh(card) } }
                    IconButton(symbol: "pin", help: card.kept ? "Kept until you take it off. Click to let it go" : "Keep it on the board", filled: card.kept) { model.keep(card) }
                    IconButton(symbol: "xmark", help: "Take it off the board") { model.remove(card) }
                }
                .opacity(isUnderPointer ? 1 : 0.55)
            }
            if !card.problem.isEmpty {
                Label(card.problem, systemImage: "exclamationmark.circle")
                    .font(Typeface.detail)
                    .foregroundStyle(Palette.problem)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if card.isLive, card.blocks.isEmpty, card.problem.isEmpty {
                Text("Reading it…").font(Typeface.detail).foregroundStyle(.secondary)
            }
            BoardBlocksView(blocks: card.blocks)
        }
        .onHover { isUnderPointer = $0 }
    }
}

/// Cards in as many columns as there is room for, each under the shortest one so far.
/// A wide card takes the whole width.
struct BoardLayout: Layout {
    struct IsWide: LayoutValueKey { static let defaultValue = false }

    private static let gap: CGFloat = 12
    private static let slimmest: CGFloat = 320

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? Self.slimmest
        return CGSize(width: width, height: arranged(subviews, width: width).map(\.maxY).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, place) in zip(subviews, arranged(subviews, width: bounds.width)) {
            view.place(
                at: CGPoint(x: bounds.minX + place.minX, y: bounds.minY + place.minY),
                proposal: ProposedViewSize(width: place.width, height: place.height))
        }
    }

    private func arranged(_ subviews: Subviews, width: CGFloat) -> [CGRect] {
        Self.places(width: width, wide: subviews.map { $0[IsWide.self] }) { index, width in
            subviews[index].sizeThatFits(ProposedViewSize(width: width, height: nil)).height
        }
    }

    static func places(width: CGFloat, wide: [Bool], height: (Int, CGFloat) -> CGFloat) -> [CGRect] {
        let columns = max(1, Int((width + gap) / (slimmest + gap)))
        let column = (width - gap * CGFloat(columns - 1)) / CGFloat(columns)
        var ends = [CGFloat](repeating: 0, count: columns)
        return wide.enumerated().map { index, isWide in
            if isWide || columns == 1 {
                let place = CGRect(x: 0, y: ends.max() ?? 0, width: width, height: height(index, width))
                ends = ends.map { _ in place.maxY + gap }
                return place
            }
            let shortest = ends.indices.min { ends[$0] < ends[$1] } ?? 0
            let place = CGRect(
                x: CGFloat(shortest) * (column + gap), y: ends[shortest], width: column, height: height(index, column))
            ends[shortest] = place.maxY + gap
            return place
        }
    }
}
