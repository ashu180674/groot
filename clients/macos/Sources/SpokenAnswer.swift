// What a spoken reply to a confirmation card means.
//
// Only a plain yes does the step, so a reply is read word by word: every word
// has to agree, say to do that very step, change nothing ("please"), or say
// back a phrase of the card itself. A single word that does none of these, or a
// question, makes it the user's own words, which go to Groot instead.

import Foundation

/// What a spoken reply to "Should I …?" means.
enum SpokenAnswer: Equatable {
    /// Nothing but a yes: every word agrees, or says to do that very step.
    case yes
    /// Nothing but a no.
    case no
    /// "Hold on": the card stays, and a countdown stops.
    case wait
    /// Anything else: a change, a condition, a question, or someone in the room.
    case words

    /// Longer than this is someone talking, however agreeable.
    private static let longestYes = 12

    private static let yesWords: Set<String> = [
        "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "alright", "confirm", "confirmed", "proceed", "approve",
        "approved", "affirmative", "absolutely", "definitely", "exactly", "correct", "haan",
    ]
    private static let noWords: Set<String> = [
        "no", "nope", "nah", "never", "stop", "cancel", "dont", "abort", "nevermind", "nahi", "nahin", "mat",
    ]
    private static let waiting: Set<String> = ["wait", "hmm", "hm"]
    /// Words that change nothing about a yes, a no or an order to send.
    private static let fillers: Set<String> = [
        "please", "now", "just", "then", "and", "it", "that", "this", "them", "the", "already", "groot", "hey",
        "thanks", "button", "key", "message", "one", "great", "perfect", "good", "cool", "nice", "fine",
        "actually", "um", "umm", "uh", "uhh", "er", "erm", "oh",
    ]
    /// Ending on one of these, a sentence was cut off: "send it and…".
    private static let dangling: Set<String> = ["and", "then", "the"]
    /// Doing any step on a card, in so many words.
    private static let pressing: Set<String> = ["press", "click", "hit", "tap"]
    private static let sending: Set<String> = ["send", "submit", "post"]
    private static let removing: Set<String> = ["delete", "remove", "erase", "trash"]
    private static let buying: Set<String> = ["buy", "purchase", "order"]
    private static let returnKey: Set<String> = ["enter", "return"]
    /// Words that name nothing: saying only these back says nothing about the card.
    private static let empty: Set<String> = [
        "to", "in", "on", "at", "by", "for", "from", "with", "of", "as", "into", "via", "and", "or", "the", "a", "an",
        "my", "your", "what", "who", "whom", "where", "when", "which", "why", "how", "is", "be", "you", "i", "it",
        "that", "this",
    ]
    private static let joining: Set<String> = ["and", "or"]
    /// Verbs whose card is about a person even without a "to".
    private static let toSomeone: Set<String> = ["message", "reply", "email", "text", "ask", "tell", "call"]

    /// "Don't ask, just send it" is no "don't": it goes before the rest is read.
    /// Only where the clause ends there: "don't ask Ariel to…" is about Ariel.
    private static let aboutAsking =
        #"\b(?:you )?(?:(?:no|dont|do not) (?:need|have) to (?:ask|confirm)|(?:dont|do not|stop|without) ask(?:ing)?)"#
        + #"(?: me)?(?: again| anymore| every time)?\b"#
        + #"(?=\s*(?:$|[^\w\s]|(?:just|and|then|send|submit|post|press|hit|click|go|do)\b))"#
    /// Asking Groot to do it, the one question that is a yes: "can you send it?"
    private static let request = #"\b(?:can|could) you\b"#
    /// Phrases that say yes, no, wait or nothing, each read as that one word.
    private static let phrases: [(pattern: String, word: String)] = [
        (#"\b(?:do not|not now|not yet|never mind|(?:leave|skip|forget) (?:it|that)|dont bother)\b"#, "no"),
        (request, ""),
        (#"\b(?:you can|i (?:already )?(?:told|asked) you(?: already)?(?: to)?|i (?:already )?said(?: to)?|"#
            + #"(?:i want|i need|i would like|id like) you to|for me|thank you|thats (?:it|the one))\b"#, ""),
        (#"\b(?:go ahead|go for it|sure why not|do (?:it|that)|please do|of course|all good|im sure|i (?:confirm|approve)|"#
            + #"thats (?:right|fine|correct|good|perfect)|its (?:right|correct|good|perfect)|"#
            + #"(?:(?:it|that|this|everything) )?(?:all )?(?:looks|sounds) (?:good|right|fine|great|perfect|correct)"#
            + #"(?: to me)?|kar do)\b"#, "yes"),
        (#"\b(?:hold on|hang on|let me (?:check|think|see|read|look)|(?:give me|just|wait)? ?"#
            + #"(?:a|one) (?:second|sec|moment|minute))\b"#, "wait"),
    ]

    /// Lower case, without apostrophes, so "don't" is one word.
    private static func lowered(_ text: String) -> String {
        text.lowercased().replacingOccurrences(of: "’", with: "").replacingOccurrences(of: "'", with: "")
    }

    private static func split(_ text: String) -> [String] {
        lowered(text).split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init)
    }

    private static func replace(_ pattern: String, in text: String, with word: String) -> String {
        text.replacingOccurrences(of: pattern, with: " \(word) ", options: .regularExpression)
    }

    /// The words, with the phrases above read. `minding`: "don't ask" may be
    /// the answer itself, so it stays.
    private static func words(_ text: String, minding: Bool = false) -> [String] {
        let said = minding ? lowered(text) : replace(aboutAsking, in: lowered(text), with: "")
        return split(phrases.reduce(split(said).joined(separator: " ")) { replace($1.pattern, in: $0, with: $1.word) })
    }

    /// "Send it?" and "can I send it?" ask; "can you send it?" tells.
    private static func isQuestion(_ text: String) -> Bool {
        text.contains("?") && lowered(text).range(of: request, options: .regularExpression) == nil
    }

    /// The card's own words, which a reply may say back: not what it quotes or
    /// rules out ("not Monday"), and every part of a list marked as one.
    private static func own(_ card: String) -> [String] {
        let left = [
            (#"\b(?:saying|(?:that|which) (?:says|reads))\b.*|:\s.*"#, ""),
            (#"\b(?:not|except|without|but|instead of|unless|if)\b[^,;.]*"#, ""),
            (#"&|,(?=[^.;]*\b(?:and|or)\b)"#, "and"),
        ]
        return split(left.reduce(lowered(Commit.unquoted(card))) { replace($1.0, in: $0, with: $1.1) })
    }

    /// How many words at the start of `said` are a phrase of the card's: one that
    /// names something, and not just a part of a list ("Ariel" of "Ariel and Sam").
    /// `after` limits what may come before it in the card.
    private static func phrase(_ said: ArraySlice<String>, in card: [String], after: (Int) -> Bool = { _ in true }) -> Int {
        card.indices.filter(after).map { start in
            let same = zip(said, card[start...]).prefix { $0 == $1 }.count
            guard start == 0 || !joining.contains(card[start - 1]) else { return 0 }
            return (0...same).last { count in
                let end = start + count
                return !empty.isSuperset(of: card[start..<end]) && (end == card.count || !joining.contains(card[end]))
            } ?? 0
        }.max() ?? 0
    }

    /// The same, where "to Ariel" also says back "with Ariel" and "Send Ariel…".
    private static func restated(_ said: ArraySlice<String>, in card: [String]) -> Int {
        let whole = phrase(said, in: card)
        guard said.first == "to", whole == 0 else { return whole }
        let someone = phrase(said.dropFirst(), in: card) { $0 == 1 || ($0 > 1 && card[$0 - 1] == "with") }
        return someone > 0 ? someone + 1 : 0
    }

    /// Whether each word is `known` or part of a phrase the card has too.
    private static func follows(_ words: [String], _ card: [String], knowing known: Set<String>) -> Bool {
        var rest = words[...]
        while let word = rest.first {
            let count = max(restated(rest, in: card), known.contains(word) ? 1 : 0)
            guard count > 0 else { return false }
            rest = rest.dropFirst(count)
        }
        return true
    }

    /// Ways to say "do it" for a card: its own verb, or another for the same
    /// thing. Never another step: "restart" is no yes to shutting down.
    private static func doing(_ card: String, _ own: [String], _ commit: Commit?) -> Set<String> {
        let same: Set<String> =
            switch commit {
            case .send: sending.union(returnKey)
            case .remove: removing
            case .pay where !buying.union(["place"]).isDisjoint(with: own.prefix(1)): buying
            case .pay, .system, nil: []
            }
        return pressing.union(same).union(own.prefix(1)).union((commit?.verbs ?? []).intersection(split(card)))
    }

    /// How `text` answers `card`, whose step commits to `commit`. "Send it" is a
    /// yes to sending and never to deleting, and "rename it" to a card that
    /// starts "Rename…". Nil when nothing was said.
    static func parse(_ text: String, to card: String, for commit: Commit?) -> SpokenAnswer? {
        guard text.contains(where: \.isLetter) else { return nil }
        let own = own(card), named = Set(own.prefix(1))
        var words = words(text, minding: own.contains("ask"))
        if own.contains("to") || !named.isDisjoint(with: toSomeone) {
            words = split(replace(#"\b(?:to )?(?:her|him|them)\b"#, in: words.joined(separator: " "), with: ""))
        }
        let agreeing = yesWords.union(fillers).union(doing(card, own, commit))
        if follows(words, own, knowing: agreeing.union(noWords).union(waiting)) {
            // "Yes, cancel it" is a yes to a card that asks to cancel.
            let refusing = words.contains(where: yesWords.contains) ? noWords.subtracting(named) : noWords
            if words.contains(where: refusing.contains) { return .no }
            if words.contains(where: { $0 == "wait" }) { return .wait }
        }
        let says = yesWords.union(doing(card, own, commit))
        let yes = words.contains(where: says.contains) && !dangling.contains(words.last ?? "") && !isQuestion(text)
        return yes && words.count <= longestYes && follows(words, own, knowing: agreeing) ? .yes : .words
    }

    /// Whether a no is anywhere in it. Enough to stop a countdown, whoever said it.
    static func objects(_ text: String) -> Bool {
        words(text, minding: true).contains { noWords.contains($0) || $0 == "not" }
    }

    /// Whether all the user said is to send what is on the screen: "submit it",
    /// "yeah, please press enter, send it". A person, a time, a condition, a
    /// question or anything else in it makes it a request to work on, not an order.
    static func ordersSending(_ text: String) -> Bool {
        let words = words(text)
        let presses = words.contains(where: pressing.contains) && words.contains(where: returnKey.contains)
        guard presses || words.contains(where: sending.contains), words.count <= longestYes,
            !dangling.contains(words.last ?? ""), !isQuestion(text)
        else { return false }
        return words.allSatisfy(yesWords.union(fillers).union(pressing).union(sending).union(returnKey).contains)
    }

    /// Part of `Groot --self-test`.
    static func selfTest() -> Bool {
        let card = "Share the notes from Friday, not Monday, with Ariel"
        let cases: [(String, Commit?, SpokenAnswer?)] = [
            ("Share it", nil, .yes),
            ("Rename it", nil, .words),
            // Saying the card back is a yes; saying anything else with it isn't.
            ("Yes, share the notes with Ariel", nil, .yes),
            ("Yes, send it to Ariel", .send, .yes),
            ("Yes, send it to Sam", .send, .words),
            ("Yes, but not to Ariel", .send, .words),
            ("Yes, not Friday", .send, .words),
            ("Ariel", .send, .words),
            ("Yes.", .send, .yes),
            ("Yeah, do it.", .send, .yes),
            ("Go ahead", .remove, .yes),
            ("Send it!", .send, .yes),
            ("Confirm", .pay, .yes),
            ("OK", nil, .yes),
            ("Okay, hit enter and submit it please.", .send, .yes),
            ("Press send, just send it.", .send, .yes),
            ("No need to ask me again, just send it", .send, .yes),
            ("Don't ask, submit it", .send, .yes),
            ("I already told you, yes", .send, .yes),
            ("That's fine, go ahead", nil, .yes),
            ("Yes, delete it", .remove, .yes),
            ("No.", .send, .no),
            ("Stop", nil, .no),
            ("Cancel that", .pay, .no),
            ("Don't send it", .send, .no),
            ("No, don't do it", .send, .no),
            ("Yes, no wait, stop", .send, .no),
            ("Not now", .send, .no),
            ("Don't ask, don't send it", .send, .no),
            ("Wait", nil, .wait),
            ("Hold on, let me check", .send, .wait),
            ("Hmm, let me think", nil, .wait),
            ("Give me a second", nil, .wait),
            // A change, a condition or a question is never a yes.
            ("Yes, but change Friday to Monday", .send, .words),
            ("Change Friday to Monday first", .send, .words),
            ("No, send it to Sam instead", .send, .words),
            ("Yes, if Ariel is still there", .send, .words),
            ("Send it at 5", .send, .words),
            ("Send it to", .send, .words),
            ("Is that the right Ariel?", .send, .words),
            ("Send it", .remove, .words),
            ("Delete it", .send, .words),
            ("Don't ask me again", .send, .words),
            ("I know", .send, .words),
            ("yes so anyway as I was saying the meeting moved to Friday", .send, .words),
            ("", .send, nil),
            ("…", .send, nil),
        ]
        // What a card quotes isn't the card's own word, and a list isn't one of its parts.
        let quoting = "Send 'I told Sam never to come on Friday at 5, what do you say?' to Ariel in Slack"
        let others: [(String, String, Commit?, SpokenAnswer?)] = [
            ("Yes, send it to Ariel in Slack", quoting, .send, .yes),
            ("Yes, send it to her", quoting, .send, .yes),
            ("Alright, send it", quoting, .send, .yes),
            ("Yes, that's it", quoting, .send, .yes),
            ("Yes, I want you to send it", quoting, .send, .yes),
            ("Yeah, that looks good to me, send it", quoting, .send, .yes),
            ("Can you send it?", quoting, .send, .yes),
            ("Don't ask, just send it", quoting, .send, .yes),
            ("Send it without asking", quoting, .send, .yes),
            ("Never send it", quoting, .send, .no),
            ("Don't send it to Ariel", quoting, .send, .no),
            ("Yes, send it to Sam", quoting, .send, .words),
            ("Send it at 5", quoting, .send, .words),
            ("Yes, Friday", quoting, .send, .words),
            ("Send what?", quoting, .send, .words),
            ("Yes, come on", quoting, .send, .words),
            ("Send it?", quoting, .send, .words),
            ("Can I send it?", quoting, .send, .words),
            ("I can send it", quoting, .send, .words),
            ("You sure?", quoting, .send, .words),
            ("Not sure", quoting, .send, .words),
            ("Don't ask Ariel to send it", quoting, .send, .words),
            ("No, delete it", quoting, .send, .words),
            ("Yes, publish it", quoting, .send, .words),
            ("Don't ask", "ask Ariel to send the deck", nil, .no),
            ("Yes, ask Ariel", "ask Ariel to send the deck", nil, .yes),
            ("Yes, send it to Ariel", "Send 'Hi' to Ariel and Sam", .send, .words),
            ("Yes, send it to Ariel and Sam", "Send 'Hi' to Ariel and Sam", .send, .yes),
            ("Yes, Sam", "Send 'Hi' to Ariel and Sam", .send, .words),
            ("Yes, send it to Ariel", "Send 'Hi' to Ariel, Bob and Sam", .send, .words),
            ("Yes, send it to Ariel", "Send Ariel the deck", .send, .yes),
            ("Yes, send it to Ariel", "Send the deck from Ariel to Bob", .send, .words),
            ("Yes, send it to Bob", "Send Ariel the deck", .send, .words),
            ("Yes, send what", "Send Ariel what you wrote", .send, .words),
            ("Yes, send it to Ariel", "Send Ariel's note to Bob", .send, .words),
            ("Yes, hi", "Send Ariel a message saying hi", .send, .words),
            ("Um, okay, send it", quoting, .send, .yes),
            ("Correct", quoting, .send, .yes),
            ("Yes, exactly", quoting, .send, .yes),
            ("Sure, why not", quoting, .send, .yes),
            ("Why not?", quoting, .send, .words),
            ("Leave it", quoting, .send, .no),
            ("Nah, don't bother", quoting, .send, .no),
            ("Yes, buy it", "Place the order on Amazon", .pay, .yes),
            ("Yes, order it", "Buy the ticket", .pay, .yes),
            ("Yes, order it", "Pay the invoice", .pay, .words),
            ("Yes, cancel it", "Cancel the booking", nil, .yes),
            ("Cancel it", "Cancel the booking", nil, .no),
            ("No, don't cancel it", "Cancel the booking", nil, .no),
            ("Yes, send it to him", "Post the update in Slack", .send, .words),
            ("Restart", "Shut down the Mac", .system, .words),
            ("Yes, shut down", "Click “Shut Down…” in Finder", .system, .yes),
            ("Yes, place the order", "Place the order on Amazon", .pay, .yes),
            ("Yes, buy now", "Click “Buy now” in Safari", .pay, .yes),
        ]
        var passed = true
        for (said, card, commit, expected) in cases.map({ ($0.0, card, $0.1, $0.2) }) + others {
            let got = parse(said, to: card, for: commit)
            let ok = got == expected
            passed = passed && ok
            print("\(ok ? "ok  " : "FAIL") confirm: “\(said)” to “\(card.prefix(30))”: \(String(describing: got))")
        }
        let orders: [(String, Bool)] = [
            ("Submit it", true),
            ("Okay, hit enter and submit it please.", true),
            ("Press send, just send it.", true),
            ("can you post that for me", true),
            ("Press enter", true),
            ("I told you to send it", true),
            ("Send it to", false),
            ("Send it to Ariel", false),
            ("Send it at 5", false),
            ("Don't send it", false),
            ("Should I send it?", false),
            ("Did you send it?", false),
            ("Yes", false),
            ("Click it", false),
            ("Delete it", false),
            ("Fix the typo and send it", false),
            ("Can I post this?", false),
            ("I can send it", false),
            ("Can I send it?", false),
            ("Send it?", false),
            ("Never send it", false),
            ("Don't ask Ariel to send it", false),
            ("Send it to her", false),
            ("Alright, send it", true),
            ("I want you to send it", true),
            ("Submit it, don't ask me again", true),
        ]
        for (said, expected) in orders {
            let ok = ordersSending(said) == expected
            passed = passed && ok
            print("\(ok ? "ok  " : "FAIL") order to send: “\(said)”: \(ordersSending(said))")
        }
        let objecting = objects("I told him no way") && objects("Don't ask Ariel") && objects("never do that")
            && !objects("I told him later")
        passed = passed && objecting
        print("\(objecting ? "ok  " : "FAIL") confirm: a no anywhere stops a countdown")
        return passed
    }
}
