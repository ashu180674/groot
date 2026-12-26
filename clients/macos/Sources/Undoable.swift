// Lists of Groot's own that you take things off: what goes stays a few seconds,
// struck through, so Undo can take it back, and is really gone only after that.
import SwiftUI

@MainActor
class UndoableModel: ObservableObject {
    /// Taken off, waiting out the seconds Undo has.
    @Published private(set) var leaving: Set<String> = []
    private var waiting: [String: Task<Void, Never>] = [:]
    private static let undoSeconds = 4.0

    /// Strikes `id` through now, and does `goes` once Undo is over.
    func takeOff(_ id: String, goes: @escaping () async -> Void) {
        leaving.insert(id)
        waiting[id] = Task { [weak self] in
            try? await Task.sleep(for: .seconds(Self.undoSeconds))
            guard !Task.isCancelled else { return }
            self?.waiting[id] = nil
            await goes()
            self?.leaving.remove(id)
        }
    }

    func undo(_ id: String) {
        waiting.removeValue(forKey: id)?.cancel()
        leaving.remove(id)
    }
}

struct UndoButton: View {
    let action: () -> Void

    var body: some View {
        Button("Undo", action: action)
            .buttonStyle(.plain)
            .font(Typeface.button)
            .foregroundStyle(Palette.accent)
    }
}

/// A list of Groot's own that can be changed, and says how a change went.
@MainActor
protocol ReportingModel: ObservableObject {
    var loaded: Bool { get }
    var busy: Bool { get }
    var failed: Bool { get set }
    var message: String { get set }
    func reload() async
}
