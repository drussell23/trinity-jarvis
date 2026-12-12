//  ContextBias.swift
//  JARVISAudio
//
//  Contextual biasing (shallow fusion) for the Parakeet EOU transducer's
//  greedy decode: the names the operator is likely to say — the assistants'
//  wake words, the apps on this Mac, the system's aliases — are favoured when
//  the acoustics are close, and never forced onto speech that is not them.
//
//  WHY OUR OWN DECODE STEP
//  -----------------------
//  FluidAudio 0.18.3 decodes the EOU model with a plain greedy RNN-T loop
//  (`RnntDecoder.decodeWithEOU`: argmax of `joint_decision`, at most two
//  symbols per encoder frame) and offers no vocabulary biasing for it — its
//  `CustomVocabulary` rescorer needs a CTC head this export does not ship, and
//  its Nemotron shallow fusion (`NemotronVocabularyBias`) is internal and
//  bound to that manager. But the EOU joint model already EXPORTS its scores:
//  `joint_decision.mlmodelc` returns `token_id`, `token_prob` (softmax of the
//  argmax) and the top-64 `top_k_ids` / `top_k_logits`; `RnntDecoder` reads
//  only `token_id`. So the bias lives here, at that seam, with no fork of the
//  library: `ParakeetEouStream` drives FluidAudio's public mel front end and
//  the same three Core ML models, and decodes with `BiasedGreedyDecoder`.
//
//  THE DECODE
//  ----------
//  The MAIN hypothesis is exactly the reference greedy decode (the model's own
//  argmax at every step), so with no context — or a weight of 0 — the
//  transcript is FluidAudio's, token for token.
//
//  A prefix trie over the phrases' piece forms (`"▁hey▁jarvis"`) matches on
//  piece TEXT, so every segmentation the decoder may spell a phrase with stays
//  matchable. At each step the main hypothesis scores the top-k tokens with a
//  bonus of `perLetter × letters` for every token that continues a phrase —
//  from a fresh word start, or from a partial match the main hypothesis has
//  already emitted ("▁h" of "▁hey"). When the biased best differs from the
//  model's argmax, a BRANCH is forked: a second hypothesis that takes the
//  biased token, carries its own prediction-network state, and keeps choosing
//  biased continuations while the main hypothesis goes on unbiased. Both
//  accumulate their log-probabilities from the fork.
//
//  Backoff is exact, because the branch is a hypothesis and not an edit:
//    • the branch emits a token that leaves the phrase → it is ABANDONED, and
//      the main hypothesis, which never left the audio's own best path, stands
//      — a partial match costs nothing and inserts nothing;
//    • the branch completes a phrase → it REPLACES the main hypothesis only if
//      its log-probability plus the phrase's bonus (perLetter × the phrase's
//      letters, segmentation-independent) beats the main hypothesis over the
//      same frames; otherwise it is dropped;
//    • the branch spells what the main hypothesis spelled → merged.
//  One branch at a time: the decode is a beam of two (a later fork takes the
//  seat only if its biased score relative to the main path beats the open
//  branch's), so its cost is at most twice the reference's, and only while a
//  phrase is open.
//
//  The weight is per TOKEN in configuration (`JARVIS_AUDIOD_STT_BIAS_WEIGHT`,
//  a log-probability bonus, the scale every shallow-fusion engine uses),
//  converted to per LETTER with the vocabulary's own mean piece length, so a
//  phrase's bonus does not depend on how finely the decoder happens to split
//  it. `jarvis-audiod bench-bias` measures it on the operator's voice.

import Foundation

// MARK: - Vocabulary

/// The decoder's spelling: which ids are pieces of text, which is blank,
/// which ends an utterance — all read from the model's own vocabulary.
public struct TransducerVocabulary: Sendable {
    /// SentencePiece's word-boundary marker.
    public static let wordMarker: Unicode.Scalar = "\u{2581}"

    /// NeMo appends the RNN-T blank after the tokenizer's vocabulary.
    public let blank: Int
    /// The EOU model's end-of-utterance token (`<EOU>`), if it has one.
    public let endOfUtterance: Int?
    /// Lowercased NFC scalars of each spelling piece. Special pieces (`<…>`)
    /// are absent: they spell nothing and never advance a match.
    let spelling: [Int: [Unicode.Scalar]]
    /// Letters (scalars other than the word marker) per spelling piece, on
    /// average over the vocabulary: the per-token → per-letter conversion.
    public let meanLettersPerPiece: Double

    public init(pieces: [Int: String]) {
        blank = (pieces.keys.max() ?? -1) + 1
        endOfUtterance = pieces.first(where: { $0.value == "<EOU>" })?.key
        var spelling: [Int: [Unicode.Scalar]] = [:]
        var letters = 0, counted = 0
        for (id, piece) in pieces where !Self.isSpecial(piece) {
            let s = Array(piece.lowercased().precomposedStringWithCanonicalMapping.unicodeScalars)
            spelling[id] = s
            let n = Self.letters(s)
            if n > 0 { letters += n; counted += 1 }
        }
        self.spelling = spelling
        meanLettersPerPiece = counted > 0 ? Double(letters) / Double(counted) : 1
    }

    static func isSpecial(_ piece: String) -> Bool { piece.hasPrefix("<") && piece.hasSuffix(">") }

    static func letters(_ s: [Unicode.Scalar]) -> Int { s.reduce(0) { $0 + ($1 == wordMarker ? 0 : 1) } }

    /// `"Hey  JARVIS"` → the scalars of `"▁hey▁jarvis"`: the form the
    /// decoder's pieces spell it in.
    static func pieceForm(_ phrase: String) -> [Unicode.Scalar] {
        var out: [Unicode.Scalar] = []
        for word in phrase.lowercased().precomposedStringWithCanonicalMapping.split(whereSeparator: { $0.isWhitespace }) {
            out.append(wordMarker)
            out.append(contentsOf: word.unicodeScalars)
        }
        return out
    }
}

// MARK: - Phrase trie

/// A prefix trie over the phrases' piece forms, by Unicode scalar.
public struct BiasTrie: Sendable, Equatable {
    struct Node: Sendable, Equatable {
        var children: [UInt32: Int] = [:]
        var terminal = false
        /// The phrase this node completes, as the backend sent it.
        var phrase: String?
        /// The piece-form scalars from the root to here: what a branch at
        /// this node has read the audio as, wherever it forked.
        var path: [Unicode.Scalar] = []
    }

    static let root = 0
    private(set) var nodes: [Node] = [Node()]
    /// Distinct usable phrases in the trie.
    public private(set) var count = 0

    public init(phrases: [String]) {
        for p in phrases {
            let form = TransducerVocabulary.pieceForm(p)
            guard TransducerVocabulary.letters(form) > 0 else { continue }
            var n = Self.root
            for s in form {
                if let next = nodes[n].children[s.value] {
                    n = next
                } else {
                    nodes.append(Node(path: nodes[n].path + [s]))
                    nodes[n].children[s.value] = nodes.count - 1
                    n = nodes.count - 1
                }
            }
            if !nodes[n].terminal { nodes[n].terminal = true; nodes[n].phrase = p; count += 1 }
        }
    }

    public var isEmpty: Bool { count == 0 }

    func isTerminal(_ n: Int) -> Bool { nodes[n].terminal }

    /// The phrase node `n` completes, or nil when it completes none.
    func phrase(at n: Int) -> String? { nodes[n].phrase }

    /// What node `n` spells, as words ("hey jar").
    func prefix(at n: Int) -> String {
        String(String.UnicodeScalarView(nodes[n].path))
            .split(separator: Character(TransducerVocabulary.wordMarker)).joined(separator: " ")
    }

    /// The node reached by spelling `piece` from `n`, or nil if it leaves the trie.
    func walk(_ n: Int, _ piece: [Unicode.Scalar]) -> Int? {
        var at = n
        for s in piece {
            guard let next = nodes[at].children[s.value] else { return nil }
            at = next
        }
        return at
    }
}

/// What the decoder biases toward for one utterance: the trie and its weight.
public struct BiasContext: Sendable, Equatable {
    public let trie: BiasTrie
    /// Log-probability bonus per letter of a phrase.
    public let perLetter: Double

    public init(trie: BiasTrie, perLetter: Double) {
        self.trie = trie
        self.perLetter = perLetter
    }

    /// nil when it would bias nothing (no phrase, or no weight).
    public static func make(phrases: [String], weightPerToken: Double, vocabulary: TransducerVocabulary) -> BiasContext? {
        let trie = BiasTrie(phrases: phrases)
        guard !trie.isEmpty, weightPerToken > 0, weightPerToken.isFinite else { return nil }
        return BiasContext(trie: trie, perLetter: weightPerToken / vocabulary.meanLettersPerPiece)
    }
}

// MARK: - The transducer's step, behind a protocol

/// One joint evaluation: the model's top-k with their logits, its own argmax,
/// and the log of the softmax normaliser (so `logit - logZ` is a log-probability).
public struct JointScores: Sendable, Equatable {
    public var ids: [Int]
    public var logits: [Float]
    public var best: Int
    public var logZ: Float

    public init(ids: [Int], logits: [Float], best: Int, logZ: Float) {
        self.ids = ids; self.logits = logits; self.best = best; self.logZ = logZ
    }

    func logProb(_ i: Int) -> Double { Double(logits[i] - logZ) }

    /// The log-probability of the model's own choice.
    var bestLogProb: Double {
        if let i = ids.firstIndex(of: best) { return logProb(i) }
        return Double((logits.max() ?? 0) - logZ)
    }
}

/// What the model itself said of one emitted token, read from the scores the
/// decoder chose it from -- no second decode: its log-probability (the
/// model's own, never the bias bonus) and the other top-k tokens of that
/// step, most probable first (blank and end-of-utterance are not text).
public struct TokenEvidence: Sendable, Equatable {
    public var token: Int
    public var logProb: Double
    public var alternatives: [TokenAlternative]
}

public struct TokenAlternative: Sendable, Equatable {
    public var token: Int
    public var logProb: Double
}

/// The RNN-T's prediction network and joint, as the decoder needs them. The
/// Core ML implementation is `ParakeetEouModel`; tests drive synthetic scores.
public protocol TransducerStepModel {
    associatedtype Frame
    associatedtype State
    /// The prediction network's state before any token.
    func initialState() throws -> State
    /// The state after emitting `token` from `state`.
    func advance(_ state: State, emitting token: Int) throws -> State
    /// The joint's scores for one encoder frame in `state`.
    func scores(_ frame: Frame, _ state: State) throws -> JointScores
}

// MARK: - The decoder

/// What the bias did in one utterance.
public struct BiasStats: Sendable, Equatable, Codable {
    public var forks = 0
    /// Branches that completed a phrase and won: the transcript changed.
    public var accepted = 0
    /// Branches that completed a phrase and lost to the unbiased path.
    public var rejected = 0
    /// Branches that left the phrase before completing it.
    public var abandoned = 0
    /// Branches that spelled what the main hypothesis spelled.
    public var merged = 0
    /// For each completed branch: (unbiased − branch) log-probability per
    /// letter of the phrase — the per-letter weight it needed to win.
    public var deficitsPerLetter: [Double] = []
    /// Each completed branch in full: which phrase the audio was read as,
    /// whether that reading won, how far it fell short, and where it began.
    /// How close the audio came to a phrase, without any of its text.
    public var completions: [BiasCompletion] = []
    /// Each branch that began a phrase and left it (or ran out of audio)
    /// before completing it: how much of it the audio was read as, and by how
    /// far that reading trailed. The text is a prefix of a context phrase,
    /// never anything else the audio said.
    public var partials: [BiasPartial] = []

    public init() {}

    enum CodingKeys: String, CodingKey {
        case forks, accepted, rejected, abandoned, merged, completions, partials
        case deficitsPerLetter = "deficits_per_letter"
    }
}

/// One branch abandoned part-way through a phrase.
public struct BiasPartial: Sendable, Equatable, Codable {
    /// What the branch had spelled of the phrase, as words ("hey jar").
    public var prefix: String
    /// Letters of `prefix`: how far into the phrase the reading got.
    public var letters: Int
    /// (unbiased − branch) log-probability per letter the branch itself
    /// spelled, when it left (the scale `BiasCompletion.deficitPerLetter` uses).
    public var deficitPerLetter: Double
    public var atToken: Int
    public var startFrame: Int
    public var endFrame: Int

    enum CodingKeys: String, CodingKey {
        case prefix, letters
        case deficitPerLetter = "deficit_per_letter", atToken = "at_token"
        case startFrame = "start_frame", endFrame = "end_frame"
    }
}

/// One branch that spelled a whole phrase, judged against the unbiased path.
public struct BiasCompletion: Sendable, Equatable, Codable {
    /// The context phrase the branch spelled.
    public var phrase: String
    /// It won: the transcript says the phrase.
    public var accepted: Bool
    /// (unbiased − branch) log-probability per letter: the per-letter weight
    /// the phrase needed to win. Below the weight in force it won.
    public var deficitPerLetter: Double
    /// Tokens the transcript held before the phrase began.
    public var atToken: Int
    /// Encoder frames decoded before the branch forked, and when it was judged.
    public var startFrame: Int
    public var endFrame: Int

    enum CodingKeys: String, CodingKey {
        case phrase, accepted
        case deficitPerLetter = "deficit_per_letter", atToken = "at_token"
        case startFrame = "start_frame", endFrame = "end_frame"
    }
}

/// Greedy RNN-T decode with a context branch (see the file header).
public final class BiasedGreedyDecoder<Model: TransducerStepModel> {
    struct Hypothesis {
        var tokens: [Int] = []
        var state: Model.State
        /// Log-probability since the last fork.
        var score: Double = 0
        /// Trie nodes of the partial matches open at the end of `tokens`.
        var live: [Int] = []
        /// One per token: what the model said of it when it was emitted.
        var evidence: [TokenEvidence] = []
    }

    struct Branch {
        var hyp: Hypothesis
        var node: Int
        /// Letters of the phrase spelled so far; its bonus is perLetter × letters.
        var letters: Int
        /// Phrase complete: the branch now decodes unbiased until judged.
        var complete = false
        var failed = false
        /// Symbols already emitted on the current frame.
        var symbols = 0
        /// Where it forked: the transcript's length, and the frame.
        var atToken = 0
        var startFrame = 0
    }

    let model: Model
    public let vocabulary: TransducerVocabulary
    let maxSymbols: Int
    /// How many of a step's other top-k tokens each emitted token keeps.
    let maxAlternatives: Int
    private var context: BiasContext?
    private var main: Hypothesis
    private var branch: Branch?
    public private(set) var stats = BiasStats()
    /// Encoder frames decoded in this utterance.
    private var frame = 0

    public init(model: Model, vocabulary: TransducerVocabulary, maxSymbolsPerFrame: Int,
                maxAlternatives: Int = 0) throws {
        self.model = model
        self.vocabulary = vocabulary
        maxSymbols = max(1, maxSymbolsPerFrame)
        self.maxAlternatives = max(0, maxAlternatives)
        main = Hypothesis(state: try model.initialState())
    }

    /// The committed transcript's tokens (the main hypothesis).
    public var tokens: [Int] { main.tokens }
    /// What the model said of each of them, in order (one per token).
    public var evidence: [TokenEvidence] { main.evidence }

    /// Start an utterance with `context` (nil: the reference greedy decode).
    public func reset(context: BiasContext?) throws {
        self.context = context
        main = Hypothesis(state: try model.initialState())
        branch = nil
        stats = BiasStats()
        frame = 0
    }

    /// End of the utterance: an open branch never completed its phrase, so it
    /// is abandoned and the unbiased path stands.
    public func finish() {
        if let b = branch { abandon(b) }
        branch = nil
    }

    /// A branch leaves without completing its phrase: counted, and reported.
    private func abandon(_ b: Branch) {
        stats.abandoned += 1
        guard b.letters > 0, let ctx = context else { return }
        let prefix = ctx.trie.prefix(at: b.node)
        stats.partials.append(BiasPartial(prefix: prefix, letters: prefix.filter { !$0.isWhitespace }.count,
                                          deficitPerLetter: (main.score - b.hyp.score) / Double(b.letters),
                                          atToken: b.atToken, startFrame: b.startFrame, endFrame: frame))
    }

    /// Decode encoder frames in order. Returns true when the main hypothesis
    /// emitted the end-of-utterance token, after which (like the reference)
    /// the rest of these frames are not decoded.
    @discardableResult
    public func decode(_ frames: [Model.Frame]) throws -> Bool {
        for f in frames {
            let eou = try decodeMain(f)
            try decodeBranch(f)
            judge()
            frame += 1
            if eou { return true }
        }
        return false
    }

    // MARK: main

    private func decodeMain(_ frame: Model.Frame) throws -> Bool {
        var s = 0
        while s < maxSymbols {
            let sc = try model.scores(frame, main.state)
            let plain = sc.best
            if let ctx = context, let pick = biasedPick(sc, from: main.live + [BiasTrie.root], ctx),
               pick.token != plain, keepsBeam(pick, sc, ctx) {
                if let b = branch { abandon(b) }
                try fork(from: main, scores: sc, pick: pick, symbolsBefore: s, ctx)
            }
            main.score += sc.bestLogProb
            if plain == vocabulary.blank { break }
            if plain == vocabulary.endOfUtterance { return true }
            try emit(&main, plain, sc)
            s += 1
        }
        return false
    }

    /// The beam holds two: a new fork takes the second seat only if its
    /// biased score, relative to the main path, beats the open branch's.
    private func keepsBeam(_ pick: Pick, _ sc: JointScores, _ ctx: BiasContext) -> Bool {
        guard let b = branch else { return true }
        let fresh = sc.logProb(pick.index) + ctx.perLetter * Double(pick.letters) - sc.bestLogProb
        let open = b.hyp.score + ctx.perLetter * Double(b.letters) - main.score
        return fresh > open
    }

    private struct Pick { var token: Int; var index: Int; var node: Int; var letters: Int }

    /// The biased argmax over the top-k, when it is a phrase continuation that
    /// beats the model's own choice.
    private func biasedPick(_ sc: JointScores, from nodes: [Int], _ ctx: BiasContext) -> Pick? {
        var best: Pick?
        var bestValue = sc.bestLogProb + bonusIfContinues(sc.best, from: nodes, ctx)
        for (i, id) in sc.ids.enumerated() where id != sc.best {
            guard let c = continuation(id, from: nodes, ctx) else { continue }
            let v = sc.logProb(i) + ctx.perLetter * Double(c.letters)
            if v > bestValue { bestValue = v; best = Pick(token: id, index: i, node: c.node, letters: c.letters) }
        }
        return best
    }

    private func bonusIfContinues(_ id: Int, from nodes: [Int], _ ctx: BiasContext) -> Double {
        continuation(id, from: nodes, ctx).map { ctx.perLetter * Double($0.letters) } ?? 0
    }

    /// The deepest node `id` reaches from any of `nodes`, with the letters it spells.
    private func continuation(_ id: Int, from nodes: [Int], _ ctx: BiasContext) -> (node: Int, letters: Int)? {
        guard id != vocabulary.blank, let piece = vocabulary.spelling[id] else { return nil }
        let letters = TransducerVocabulary.letters(piece)
        guard letters > 0 else { return nil }
        for n in nodes { if let m = ctx.trie.walk(n, piece) { return (m, letters) } }
        return nil
    }

    private func fork(from h: Hypothesis, scores sc: JointScores, pick: Pick, symbolsBefore s: Int, _ ctx: BiasContext) throws {
        var b = Branch(hyp: h, node: pick.node, letters: pick.letters)
        b.atToken = h.tokens.count
        b.startFrame = frame
        b.hyp.score = sc.logProb(pick.index)
        main.score = 0                     // both are scored from the fork
        try emit(&b.hyp, pick.token, sc)
        b.symbols = s + 1
        b.complete = ctx.trie.isTerminal(pick.node)
        branch = b
        stats.forks += 1
    }

    // MARK: branch

    private func decodeBranch(_ frame: Model.Frame) throws {
        guard var b = branch, let ctx = context else { return }
        defer { b.symbols = 0; branch = b }
        while b.symbols < maxSymbols, !b.failed {
            let sc = try model.scores(frame, b.hyp.state)
            var token = sc.best, value = sc.bestLogProb
            var step: (node: Int, letters: Int)?
            if !b.complete {
                // Biased choice among the top-k; a token that does not
                // continue the phrase gets no bonus.
                if let c = continuation(sc.best, from: [b.node], ctx) {
                    step = c; value += ctx.perLetter * Double(c.letters)
                }
                for (i, id) in sc.ids.enumerated() where id != sc.best {
                    guard let c = continuation(id, from: [b.node], ctx) else { continue }
                    let v = sc.logProb(i) + ctx.perLetter * Double(c.letters)
                    if v > value { value = v; token = id; step = c }
                }
            }
            let i = sc.ids.firstIndex(of: token)
            b.hyp.score += i.map { sc.logProb($0) } ?? sc.bestLogProb
            if token == vocabulary.blank { break }
            if !b.complete {
                guard let c = step else { b.failed = true; break }      // left the phrase
                b.node = c.node
                b.letters += c.letters
                b.complete = ctx.trie.isTerminal(c.node)
            } else if token == vocabulary.endOfUtterance {
                break
            }
            try emit(&b.hyp, token, sc)
            b.symbols += 1
        }
    }

    /// At each frame's end: abandon, judge, or merge the branch.
    private func judge() {
        guard let b = branch else { return }
        if b.failed {
            abandon(b)
            branch = nil
        } else if b.complete, let ctx = context {
            let letters = Double(b.letters)
            let deficit = (main.score - b.hyp.score) / letters
            stats.deficitsPerLetter.append(deficit)
            let won = b.hyp.score + ctx.perLetter * letters > main.score
            stats.completions.append(BiasCompletion(phrase: ctx.trie.phrase(at: b.node) ?? "", accepted: won,
                                                    deficitPerLetter: deficit, atToken: b.atToken,
                                                    startFrame: b.startFrame, endFrame: frame))
            if won {
                main = b.hyp
                main.score = 0
                stats.accepted += 1
            } else {
                stats.rejected += 1
            }
            branch = nil
        } else if b.hyp.tokens == main.tokens {
            stats.merged += 1
            branch = nil
        }
    }

    // MARK: emission

    private func emit(_ h: inout Hypothesis, _ token: Int, _ sc: JointScores) throws {
        h.tokens.append(token)
        h.evidence.append(evidence(of: token, in: sc))
        h.state = try model.advance(h.state, emitting: token)
        guard let ctx = context else { return }
        guard let piece = vocabulary.spelling[token], TransducerVocabulary.letters(piece) > 0 else {
            h.live = []                    // a special token breaks every match
            return
        }
        var next: [Int] = []
        for n in h.live + [BiasTrie.root] {
            if let m = ctx.trie.walk(n, piece), !next.contains(m) { next.append(m) }
        }
        h.live = next
    }

    /// The model's own word on `token` at the step it was emitted.
    private func evidence(of token: Int, in sc: JointScores) -> TokenEvidence {
        let own = sc.ids.firstIndex(of: token).map { sc.logProb($0) } ?? sc.bestLogProb
        var others: [TokenAlternative] = []
        if maxAlternatives > 0 {
            for (i, id) in sc.ids.enumerated()
            where id != token && id != vocabulary.blank && id != vocabulary.endOfUtterance && vocabulary.spelling[id] != nil {
                others.append(TokenAlternative(token: id, logProb: sc.logProb(i)))
            }
            others.sort { $0.logProb > $1.logProb }
            if others.count > maxAlternatives { others.removeLast(others.count - maxAlternatives) }
        }
        return TokenEvidence(token: token, logProb: own, alternatives: others)
    }
}

// MARK: - Recognition evidence

extension RecognitionEvidence {
    /// Words from a decode's token evidence: a token whose spelling begins
    /// with the word marker begins a word; a special token spells nothing.
    /// `decode` turns token ids into text (the recogniser's own tokenizer).
    public static func make(evidence: [TokenEvidence], vocabulary: TransducerVocabulary,
                            decode: ([Int]) -> String) -> RecognitionEvidence {
        var groups: [[TokenEvidence]] = []
        for e in evidence {
            guard let piece = vocabulary.spelling[e.token] else { continue }
            if piece.first == TransducerVocabulary.wordMarker || groups.isEmpty { groups.append([e]) }
            else { groups[groups.count - 1].append(e) }
        }
        var words: [Word] = []
        var total = 0.0, count = 0
        for g in groups {
            let ids = g.map(\.token)
            let text = decode(ids).trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { continue }
            let weakest = g.indices.min { g[$0].logProb < g[$1].logProb } ?? 0
            var alternatives: [Alternative] = []
            for alt in g[weakest].alternatives {
                var swapped = ids
                swapped[weakest] = alt.token
                let said = decode(swapped).trimmingCharacters(in: .whitespacesAndNewlines)
                guard !said.isEmpty, said != text, !alternatives.contains(where: { $0.text == said }) else { continue }
                alternatives.append(Alternative(text: said, deltaLogProb: alt.logProb - g[weakest].logProb))
            }
            let mean = g.reduce(0.0) { $0 + $1.logProb } / Double(g.count)
            words.append(Word(text: text, confidence: exp(g[weakest].logProb), meanConfidence: exp(mean),
                              alternatives: alternatives))
            total += g.reduce(0.0) { $0 + $1.logProb }
            count += g.count
        }
        return RecognitionEvidence(words: words, confidence: count > 0 ? exp(total / Double(count)) : 1,
                                   minWordConfidence: words.map(\.confidence).min() ?? 1)
    }
}
