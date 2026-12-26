// What the board's lists and pages are made of: a scrolled list, a page opened from
// it with the way back, rows on one sheet, a note, and how a change went.
import SwiftUI

/// A section's list, scrolled as one.
struct LibraryList<Content: View>: View {
    var problem = ""
    @ViewBuilder let content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if !problem.isEmpty { LibraryProblem(problem) }
                content
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14)
            .padding(.bottom, 14)
        }
        .scrollBounceBehavior(.basedOnSize)
    }
}

/// One thing opened from a list, with the way back and what can be done to it.
struct LibraryPage<Trailing: View, Content: View>: View {
    let title: String
    let back: () -> Void
    @ViewBuilder let trailing: Trailing
    @ViewBuilder let content: Content

    var body: some View {
        LibraryList {
            HStack(spacing: 8) {
                IconButton(symbol: "chevron.left", help: "Back", action: back)
                Text(title).font(Typeface.lead).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                trailing
            }
            content
        }
    }
}

/// The name over a part of a list, how many are in it, and what can be done to it.
struct LibraryHeading<Trailing: View>: View {
    let title: String
    var count = 0
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(spacing: 8) {
            Text(count == 0 ? title : "\(title) · \(count)").font(Typeface.title)
            Spacer(minLength: 0)
            trailing
        }
        .padding(.leading, 4)
    }
}

extension LibraryHeading where Trailing == EmptyView {
    init(title: String, count: Int = 0) { self.init(title: title, count: count) { EmptyView() } }
}

/// Rows of one list, on one sheet.
struct LibraryRows<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View { VStack(alignment: .leading, spacing: 0) { content }.onSheet() }
}

struct LibraryRow: View {
    let symbol, title, detail: String
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack(spacing: 10) {
                Image(systemName: symbol).font(Typeface.body).foregroundStyle(Palette.accent).frame(width: 20)
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(Typeface.body).lineLimit(2)
                    if !detail.isEmpty { Text(detail).font(Typeface.detail).foregroundStyle(.secondary).lineLimit(2) }
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.system(size: 9, weight: .bold)).foregroundStyle(.tertiary)
            }
            .multilineTextAlignment(.leading)
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct LibraryNote: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(Typeface.detail)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
            .padding(14)
    }
}

struct LibraryProblem: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Label(text, systemImage: "exclamationmark.circle").font(Typeface.detail).foregroundStyle(Palette.problem)
    }
}

/// One line to type in and the button that takes it. What was typed stays when it was refused.
struct LibraryField: View {
    let prompt, button: String
    let isBusy: Bool
    /// Whether it was taken.
    let take: (String) async -> Bool
    @State private var draft = ""

    private var typed: String { draft.trimmingCharacters(in: .whitespaces) }

    var body: some View {
        HStack(spacing: 8) {
            TextField(prompt, text: $draft).grootField().onSubmit(submit)
            Button(button, action: submit).buttonStyle(.primary).disabled(typed.isEmpty || isBusy)
        }
    }

    private func submit() {
        let asked = typed
        guard !asked.isEmpty, !isBusy else { return }
        Task { if await take(asked) { draft = "" } }
    }
}

/// In place of a list that hasn't come yet, or couldn't.
struct LibraryWaiting<Model: ReportingModel>: View {
    @ObservedObject var model: Model

    var body: some View {
        if model.loaded {
            EmptyView()
        } else if model.failed {
            HStack {
                LibraryProblem(model.message)
                Spacer()
                Button("Try Again") { Task { await model.reload() } }.buttonStyle(.secondary)
            }
        } else {
            ProgressView().controlSize(.small).padding(4)
        }
    }
}

/// How a change goes, at the foot of the board. A success leaves by itself.
struct ReportNotice<Model: ReportingModel>: View {
    @ObservedObject var model: Model
    private static var readingSeconds: Double { 4 }

    var body: some View {
        if model.loaded, !model.message.isEmpty {
            Notice {
                HStack(spacing: 8) {
                    StatusLine(busy: model.busy, failed: model.failed, message: model.message)
                    if model.failed { IconButton(symbol: "xmark", help: "Close") { model.message = "" } }
                }
            }
            .padding(14)
            .task(id: [model.message, "\(model.busy)"]) {
                guard !model.busy, !model.failed else { return }
                try? await Task.sleep(for: .seconds(Self.readingSeconds))
                if !Task.isCancelled { model.message = "" }
            }
        }
    }
}

/// Something at the foot of the board, over what is on it.
struct Notice<Content: View>: View {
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
