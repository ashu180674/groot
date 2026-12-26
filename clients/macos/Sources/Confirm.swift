// Asking the user before a step that sends, posts, buys, books, deletes or
// shares: the Groot panel shows the step with Do it and Stop, and it can also
// be answered out loud, in any words.
// Whichever comes first (a click, a spoken answer, or Esc) decides, and the
// card closes. Only a plain yes does the step. A plain no doesn't, and neither
// does anything else said to the card ("change Friday to Monday"): those words
// go back to Groot, which does what they say.
// The microphone opens only after Groot has finished asking, so it never hears
// its own question, and closes the moment the card is answered, so a reply can
// only ever answer the card on screen.

import AppKit

/// A step that wasn't done because the user answered its card in their own words.
struct CardReply: Error { let said: String }

/// How a card was answered.
enum CardAnswer: Equatable {
    case yes
    case no
    /// In the user's own words: the step isn't done, and Groot does what they say.
    case said(String)
}

/// One pending confirmation: the panel on screen and the microphone waiting for its answer.
@MainActor
final class Confirmation {
    private let what: String
    private let commit: Commit?
    private let panel: Panel
    private var answer: CardAnswer?
    private var waiting: CheckedContinuation<CardAnswer, Never>?
    private weak var voice: VoiceLink?

    /// A timed review rather than a question: unless someone stops it by then, it goes ahead.
    /// Nil once the user has asked for time, which makes it a question.
    private var deadline: Date?

    init(_ what: String, commit: Commit?, panel: Panel, review seconds: Double? = nil) {
        self.what = what
        self.commit = commit
        self.panel = panel
        deadline = seconds.map { Date().addingTimeInterval($0) }
    }

    /// Shows the step in the panel, asks out loud, and waits for the first answer.
    /// A timed review says what it is about to do and answers yes by itself at
    /// its deadline; a no (clicked, said or Esc) before then stops it.
    func ask(voice: VoiceLink?) async -> CardAnswer {
        self.voice = voice
        let prompt: String
        if let deadline {
            panel.countdown(what, until: deadline, answer: clicked)
            prompt = "In \(Int(deadline.timeIntervalSinceNow.rounded())) seconds I'll \(what). Say stop to cancel."
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(max(0, deadline.timeIntervalSinceNow)))
                if self?.deadline != nil { self?.resolve(.yes) }
            }
        } else {
            panel.confirm(what, answer: clicked)
            prompt = "Should I \(what)?"
        }
        voice?.ask(prompt) { [weak self] heard, addressed in self?.heard(heard, addressed: addressed) }
        return await withCheckedContinuation { continuation in
            if let answer {
                continuation.resume(returning: answer)
            } else {
                waiting = continuation
            }
        }
    }

    private func clicked(_ approved: Bool) { resolve(approved ? .yes : .no) }

    /// Something said while the card is up. `addressed`: it sounds like an
    /// answer to the card; other talk leaves the card waiting.
    private func heard(_ text: String, addressed: Bool) {
        switch SpokenAnswer.parse(text, to: what, for: commit) {
        case .yes: resolve(.yes)
        case .no: resolve(.no)
        case .wait:
            guard deadline != nil else { return }
            deadline = nil
            panel.confirm(what, answer: clicked)
        case .words where addressed: resolve(.said(text))
        case .words: if deadline != nil, SpokenAnswer.objects(text) { resolve(.no) }
        case nil: break
        }
    }

    /// The first answer decides and closes the card; later ones change nothing.
    func resolve(_ answer: CardAnswer) {
        guard self.answer == nil else { return }
        self.answer = answer
        voice?.endQuestion()
        panel.endConfirm()
        waiting?.resume(returning: answer)
        waiting = nil
    }
}
