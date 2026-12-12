//  TurnClause.swift
//  JARVISAudio
//
//  Does the speaker still hold the floor, by the words they have said so far?
//
//  The ears end a turn on sound (a silence, Smart Turn's reading of the audio,
//  the speaker's learned pauses: TurnTiming.swift). Sound alone split
//  sentences in the live session of 2026-11-17: a breath after "and" or "even
//  though" ended the turn, and the fragment was answered. The streaming
//  transcript the ears already keep says what sound cannot: a turn that ends
//  on "and", "the" or "um" is not over; one that opened "even though..." has
//  not reached its main clause yet.
//
//  The words are DATA, sent by the backend (backend/voice/turn_lexicon.py,
//  from backend/config/turn_lexicon.json) and replaced whole; nothing here
//  names a word. Each match carries a strength:
//
//    hold    a turn almost never ends on it: no model end; only the held
//            ceiling (`turnHeldMaxSilenceMs`) ends the turn.
//    extend  it often does not end there, but can ("yes I can"): the early
//            end is skipped; past the speaker's own longest pause the model
//            may end it, and the held ceiling bounds it.
//
//  Without a lexicon (an older backend) every turn ends on sound, as before.

import Foundation

public struct ClauseLexicon: Sendable, Equatable, Codable {
    public enum Strength: String, Sendable, Codable { case hold, extend }

    public struct Opener: Sendable, Equatable, Codable {
        public var opens: String
        /// Words that resolve it when they follow it ("not only" ... "but").
        /// Empty: open only when the turn begins with it.
        public var resolvedBy: [String]
        public var strength: Strength
        enum CodingKeys: String, CodingKey { case opens, strength; case resolvedBy = "resolved_by" }
    }

    public struct Heads: Sendable, Equatable, Codable {
        public var name: String
        public var strength: Strength
        public var words: [String]
        enum CodingKeys: String, CodingKey { case strength, words; case name = "class" }
    }

    public var schema: String
    public var openers: [Opener]
    public var danglingHeads: [Heads]
    /// Words skipped when finding how a turn begins (fillers, the assistants' names).
    public var leading: [String]

    enum CodingKeys: String, CodingKey {
        case schema, openers, leading
        case danglingHeads = "dangling_heads"
    }

    public static let schemaName = "turn_lexicon.1"
}

/// Why the words so far hold the floor.
public struct FloorHold: Sendable, Equatable {
    public enum Kind: String, Sendable { case danglingHead = "dangling_head", openClause = "open_clause" }
    public var kind: Kind
    /// The class (a dangling head's) or the opener (an open clause's).
    public var what: String
    public var word: String
    public var strength: ClauseLexicon.Strength

    /// As it travels with a turn: "dangling_head:conjunction:and".
    public var reason: String { "\(kind.rawValue):\(what):\(word)" }
}

/// The lexicon, prepared for judging a transcript many times a second.
public struct ClauseJudge: Sendable, Equatable {
    public let lexicon: ClauseLexicon
    private let heads: [(words: [String], name: String, strength: ClauseLexicon.Strength)]
    private let openers: [(words: [String], resolvers: [[String]], opener: ClauseLexicon.Opener)]
    private let leading: Set<String>

    public static func == (a: ClauseJudge, b: ClauseJudge) -> Bool { a.lexicon == b.lexicon }

    public init?(_ lexicon: ClauseLexicon) {
        guard lexicon.schema == ClauseLexicon.schemaName else { return nil }
        self.lexicon = lexicon
        // Longest phrases first: "and then" before "and", "even though" before "though".
        heads = lexicon.danglingHeads.flatMap { h in h.words.map { (Self.words($0), h.name, h.strength) } }
            .filter { !$0.0.isEmpty }.sorted { $0.0.count > $1.0.count }
        openers = lexicon.openers.map { (Self.words($0.opens), $0.resolvedBy.map(Self.words), $0) }
            .filter { !$0.0.isEmpty }.sorted { $0.0.count > $1.0.count }
        leading = Set(lexicon.leading.flatMap(Self.words))
    }

    static func words(_ text: String) -> [String] {
        text.lowercased().split(whereSeparator: { !($0.isLetter || $0.isNumber || $0 == "'") }).map(String.init)
    }

    private static func endsWith(_ t: [String], _ p: [String]) -> Bool {
        p.count <= t.count && Array(t.suffix(p.count)) == p
    }

    private static func index(of p: [String], in t: [String], from: Int = 0) -> Int? {
        guard !p.isEmpty, t.count >= p.count, from <= t.count - p.count else { return nil }
        return (from...(t.count - p.count)).first { Array(t[$0..<($0 + p.count)]) == p }
    }

    /// Why *partial* (the words so far) is not a finished turn, or nil. A
    /// dangling head wins over an open clause (it is the stronger evidence
    /// when both are "hold"; the stronger strength wins otherwise).
    public func hold(_ partial: String) -> FloorHold? {
        let t = Self.words(partial)
        guard !t.isEmpty else { return nil }
        var found: [FloorHold] = []
        if let h = heads.first(where: { Self.endsWith(t, $0.words) }) {
            found.append(FloorHold(kind: .danglingHead, what: h.name, word: h.words.joined(separator: " "),
                                   strength: h.strength))
        }
        let begins = t.firstIndex { !leading.contains($0) } ?? t.count
        for o in openers {
            if o.resolvers.isEmpty {
                // Open when the turn begins with it (past its leading words).
                guard begins < t.count, Array(t[begins...].prefix(o.words.count)) == o.words else { continue }
                found.append(FloorHold(kind: .openClause, what: o.opener.opens, word: o.opener.opens,
                                       strength: o.opener.strength))
                break
            }
            // Open until a resolver follows its last occurrence.
            var at: Int? = nil, from = 0
            while let i = Self.index(of: o.words, in: t, from: from) { at = i; from = i + 1 }
            guard let start = at else { continue }
            let after = start + o.words.count
            let resolved = o.resolvers.contains { Self.index(of: $0, in: t, from: after) != nil }
            if !resolved {
                found.append(FloorHold(kind: .openClause, what: o.opener.opens, word: o.opener.opens,
                                       strength: o.opener.strength))
                break
            }
        }
        return found.first { $0.strength == .hold } ?? found.first
    }
}
