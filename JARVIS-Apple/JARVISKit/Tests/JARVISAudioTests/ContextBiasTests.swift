//  Contextual biasing, decoded on synthetic joint score streams: the misses
//  measured on the operator's Mac ("hey jarvis" → "hr is", "safari" → "so
//  far") are recovered, and ordinary speech is left exactly as the unbiased
//  decode had it. No model weights, no microphone.

import Foundation
import Testing
@testable import JARVISAudio

/// A transducer whose joint is a script: (frame, last token, emitted on this
/// frame already?) → logits. Anything unscripted is blank.
final class ScriptedModel: TransducerStepModel {
    typealias Frame = Int
    struct State: Equatable { var tokens: [Int] = []; var frames: [Int] = [] }

    let blank: Int
    let rule: (Int, Int?, Bool) -> [Int: Float]?
    private var scoring = 0
    private(set) var jointCalls = 0
    private(set) var advances = 0

    init(blank: Int, rule: @escaping (Int, Int?, Bool) -> [Int: Float]?) {
        self.blank = blank
        self.rule = rule
    }

    func initialState() throws -> State { State() }

    func advance(_ s: State, emitting token: Int) throws -> State {
        advances += 1
        var n = s
        n.tokens.append(token)
        n.frames.append(scoring)
        return n
    }

    func scores(_ frame: Int, _ s: State) throws -> JointScores {
        jointCalls += 1
        scoring = frame
        let emittedHere = s.frames.last == frame
        let table = rule(frame, s.tokens.last, emittedHere) ?? [blank: 10]
        let sorted = table.sorted { $0.value > $1.value }
        let m = sorted[0].value
        let logZ = m + log(sorted.reduce(Float(0)) { $0 + exp($1.value - m) })
        return JointScores(ids: sorted.map(\.key), logits: sorted.map(\.value), best: sorted[0].key, logZ: logZ)
    }
}

struct Lexicon {
    let pieces: [Int: String]
    let vocab: TransducerVocabulary
    init(_ list: [String]) {
        var p: [Int: String] = [:]
        for (i, s) in list.enumerated() { p[i] = s }
        pieces = p
        vocab = TransducerVocabulary(pieces: p)
    }
    func id(_ s: String) -> Int { pieces.first { $0.value == s }!.key }
    func text(_ ids: [Int]) -> String {
        ids.compactMap { pieces[$0] }.joined().replacingOccurrences(of: "\u{2581}", with: " ")
            .trimmingCharacters(in: .whitespaces)
    }
}

func decode(_ lex: Lexicon, _ model: ScriptedModel, frames: Int, phrases: [String], weight: Double,
            maxSymbols: Int = 2) throws -> (String, BiasStats) {
    let d = try BiasedGreedyDecoder(model: model, vocabulary: lex.vocab, maxSymbolsPerFrame: maxSymbols)
    try d.reset(context: BiasContext.make(phrases: phrases, weightPerToken: weight, vocabulary: lex.vocab))
    try d.decode(Array(0..<frames))
    d.finish()
    return (lex.text(d.tokens), d.stats)
}

extension OneAtATime {
@Suite struct ContextBiasTests {
    // ▁so ▁far ▁sa f ari ▁open ▁good ▁h r ▁is e y ▁j ar v is ▁hey <EOU> <unk>
    let lex = Lexicon(["\u{2581}so", "\u{2581}far", "\u{2581}sa", "f", "ari", "\u{2581}open", "\u{2581}good",
                       "\u{2581}h", "r", "\u{2581}is", "e", "y", "\u{2581}j", "ar", "v", "is", "\u{2581}hey",
                       "<EOU>", "<unk>"])
    var blank: Int { lex.vocab.blank }

    /// "open safari", heard by the model as "open so far": on the second word
    /// "▁so" beats "▁sa" by 1.5 nats; after "▁sa" the model itself prefers
    /// "f" → "ari" (it is the audio of "safari"), after "▁so" it says "▁far".
    func safari(trailing: String = "", goodAfterSa: Bool = false) -> ScriptedModel {
        let L = lex, b = blank
        return ScriptedModel(blank: b) { f, last, here in
            if here { return [b: 10, L.id("ari"): 1] }
            switch (f, last.map { L.pieces[$0]! }) {
            case (0, nil): return [L.id("\u{2581}open"): 9, b: 2]
            case (1, _): return [L.id("\u{2581}so"): 6, L.id("\u{2581}sa"): 4.5, b: 3]
            case (2, "\u{2581}so"): return [L.id("\u{2581}far"): 7, L.id("f"): 2, b: 2]
            case (2, "\u{2581}sa"):
                return goodAfterSa ? [L.id("\u{2581}good"): 7, L.id("f"): 1, b: 2] : [L.id("f"): 6, L.id("\u{2581}far"): 5, b: 2]
            case (3, "f"): return [L.id("ari"): 6, b: 4]
            case (4, _) where !trailing.isEmpty: return [L.id(trailing): 8, b: 1]
            default: return [b: 9, L.id("ari"): 1]
            }
        }
    }

    @Test func vocabularyFactsAreReadFromTheModel() {
        #expect(lex.vocab.blank == lex.pieces.count)                     // NeMo appends blank
        #expect(lex.vocab.endOfUtterance == lex.id("<EOU>"))
        #expect(lex.vocab.spelling[lex.id("<unk>")] == nil)              // specials spell nothing
        #expect(lex.vocab.spelling[lex.id("\u{2581}open")]?.count == 5)
        // 17 spelling pieces, 34 letters (markers excluded)
        #expect(abs(lex.vocab.meanLettersPerPiece - 34.0 / 17.0) < 1e-9)
    }

    @Test func noContextIsTheReferenceGreedyDecode() throws {
        let (plain, s0) = try decode(lex, safari(), frames: 6, phrases: [], weight: 4.5)
        #expect(plain == "open so far")
        #expect(s0 == BiasStats())
        let (zero, _) = try decode(lex, safari(), frames: 6, phrases: ["safari"], weight: 0)
        #expect(zero == "open so far")
        #expect(BiasContext.make(phrases: ["safari"], weightPerToken: 0, vocabulary: lex.vocab) == nil)
        #expect(BiasContext.make(phrases: ["  "], weightPerToken: 1, vocabulary: lex.vocab) == nil)
        #expect(BiasContext.make(phrases: [], weightPerToken: 1, vocabulary: lex.vocab) == nil)
    }

    @Test func safariWinsOverSoFar() throws {
        let (text, stats) = try decode(lex, safari(), frames: 6, phrases: ["safari"], weight: 4.5)
        #expect(text == "open safari")
        #expect(stats.forks == 1 && stats.accepted == 1)
        #expect(stats.deficitsPerLetter.count == 1 && stats.deficitsPerLetter[0] > 0)
    }

    @Test func aWeightTooSmallLeavesTheUnbiasedPath() throws {
        let (text, stats) = try decode(lex, safari(), frames: 6, phrases: ["safari"], weight: 0.3)
        #expect(text == "open so far")
        #expect(stats.accepted == 0)
    }

    /// What the bias considered is reported in full: the phrase, the verdict,
    /// the shortfall and where in the transcript and the audio it began.
    @Test func eachCompletedBranchIsReportedWithItsPhraseAndPlace() throws {
        let (_, won) = try decode(lex, safari(), frames: 6, phrases: ["safari"], weight: 4.5)
        #expect(won.completions.count == 1)
        let c = won.completions[0]
        #expect(c.phrase == "safari" && c.accepted)
        #expect(c.atToken == 1)                         // after "open"
        #expect(c.startFrame == 1 && c.endFrame >= c.startFrame)
        #expect(c.deficitPerLetter == won.deficitsPerLetter[0])

        let (text, lost) = try decode(lex, safari(), frames: 6, phrases: ["safari"], weight: 0.3)
        #expect(text == "open so far")
        // The reading lost, and says by how much: the per-letter weight it needed.
        #expect(lost.completions.count == lost.rejected)
        if let r = lost.completions.first {
            #expect(r.phrase == "safari" && !r.accepted && r.deficitPerLetter > 0)
        }
    }

    @Test func theReportNamesWhichPhraseOfSeveralWasSpelled() throws {
        let L = lex, b = blank
        let m = ScriptedModel(blank: b) { f, last, here in
            if here { return [b: 10] }
            switch (f, last.map { L.pieces[$0]! }) {
            case (0, nil): return [L.id("\u{2581}h"): 8, L.id("\u{2581}hey"): 4, b: 2]
            case (1, "\u{2581}h"): return [L.id("r"): 6, L.id("e"): 5, b: 3]
            case (2, "e"): return [L.id("y"): 6, b: 4]
            case (3, "y"), (3, "\u{2581}hey"): return [L.id("\u{2581}j"): 5, L.id("\u{2581}is"): 4.5, b: 3]
            case (3, "r"): return [L.id("\u{2581}is"): 7, b: 2]
            case (4, "\u{2581}j"): return [L.id("ar"): 6, b: 3]
            case (5, "ar"): return [L.id("v"): 5, L.id("is"): 4, b: 3]
            case (6, "v"): return [L.id("is"): 6, b: 3]
            default: return [b: 9]
            }
        }
        let (_, stats) = try decode(lex, m, frames: 8, phrases: ["hey jarvis", "safari"], weight: 4.5)
        #expect(stats.completions.map(\.phrase) == ["hey jarvis"])
        #expect(stats.completions.first?.atToken == 0)
    }

    @Test func theReportTravelsWithTheTurnInSnakeCase() throws {
        var stats = BiasStats()
        stats.completions = [BiasCompletion(phrase: "jarvis", accepted: false, deficitPerLetter: 0.75,
                                            atToken: 1, startFrame: 3, endFrame: 9)]
        stats.rejected = 1
        let turn = TurnEnd(utteranceId: "u", text: "hey jar is", speechMs: 900, reason: "model",
                           turnProbability: nil, overlappedPlayback: false, bias: stats)
        let o = try JSONSerialization.jsonObject(with: JSONEncoder().encode(turn)) as? [String: Any]
        let bias = o?["bias"] as? [String: Any]
        let first = (bias?["completions"] as? [[String: Any]])?.first
        #expect(first?["phrase"] as? String == "jarvis")
        #expect(first?["deficit_per_letter"] as? Double == 0.75)
        #expect(first?["at_token"] as? Int == 1 && first?["start_frame"] as? Int == 3)
        #expect((bias?["partials"] as? [Any])?.isEmpty == true)
        #expect(bias?["rejected"] as? Int == 1)
        #expect(try JSONDecoder().decode(TurnEnd.self, from: JSONEncoder().encode(turn)) == turn)
    }

    /// The false-insertion test: a branch opened on "▁sa" whose audio then
    /// says something else is abandoned, and the sentence is unchanged.
    @Test func ordinarySpeechStaysUnchanged() throws {
        let m = safari(goodAfterSa: true)
        let (plain, _) = try decode(lex, safari(goodAfterSa: true), frames: 6, phrases: [], weight: 0)
        let (text, stats) = try decode(lex, m, frames: 6, phrases: ["safari", "hey jarvis"], weight: 8)
        #expect(text == plain)
        #expect(stats.accepted == 0 && stats.abandoned + stats.rejected >= 1)
        // A sentence with no phrase-like token anywhere never even forks.
        let L = lex, b = blank
        let calm = ScriptedModel(blank: b) { f, _, here in
            if here { return [b: 10] }
            return f == 0 ? [L.id("\u{2581}open"): 9, L.id("\u{2581}good"): 3, b: 1] : [b: 9]
        }
        let (t2, s2) = try decode(lex, calm, frames: 3, phrases: ["safari"], weight: 8)
        #expect(t2 == "open" && s2.forks == 0)
    }

    /// "hey jarvis" → "hr is": the main path emits "▁h" itself (a partial
    /// match), so the branch forks from that open match on "e".
    @Test func heyJarvisWinsOverHrIs() throws {
        let L = lex, b = blank
        let m = ScriptedModel(blank: b) { f, last, here in
            if here { return [b: 10] }
            switch (f, last.map { L.pieces[$0]! }) {
            case (0, nil): return [L.id("\u{2581}h"): 8, L.id("\u{2581}hey"): 4, b: 2]
            case (1, "\u{2581}h"): return [L.id("r"): 6, L.id("e"): 5, b: 3]
            case (2, "e"): return [L.id("y"): 6, b: 4]
            case (3, "y"), (3, "\u{2581}hey"): return [L.id("\u{2581}j"): 5, L.id("\u{2581}is"): 4.5, b: 3]
            case (3, "r"): return [L.id("\u{2581}is"): 7, b: 2]
            case (4, "\u{2581}j"): return [L.id("ar"): 6, b: 3]
            case (5, "ar"): return [L.id("v"): 5, L.id("is"): 4, b: 3]
            case (6, "v"): return [L.id("is"): 6, b: 3]
            default: return [b: 9]
            }
        }
        let (plain, _) = try decode(lex, m, frames: 8, phrases: [], weight: 0)
        #expect(plain == "hr is")
        let (text, stats) = try decode(lex, m, frames: 8, phrases: ["hey jarvis", "jarvis"], weight: 4.5)
        #expect(text == "hey jarvis")
        #expect(stats.accepted == 1)
        // The route-by-wake-word rule then sees "jarvis".
        #expect(text.split(separator: " ").contains("jarvis"))
    }

    @Test func anOpenBranchAtTheEndIsAbandoned() throws {
        // The audio stops after "▁sa f": the phrase never completes.
        let L = lex, b = blank
        let m = ScriptedModel(blank: b) { f, last, here in
            if here { return [b: 10] }
            switch (f, last.map { L.pieces[$0]! }) {
            case (0, nil): return [L.id("\u{2581}so"): 6, L.id("\u{2581}sa"): 5, b: 3]
            case (1, "\u{2581}sa"): return [L.id("f"): 6, b: 5]
            default: return [b: 9]
            }
        }
        let (text, stats) = try decode(lex, m, frames: 3, phrases: ["safari"], weight: 6)
        #expect(text == "so")
        #expect(stats.accepted == 0 && stats.abandoned == 1)
        // How far the reading got is reported: "saf" of "safari", from the start.
        #expect(stats.partials.count == 1)
        if let p = stats.partials.first {
            #expect(p.prefix == "saf" && p.letters == 3 && p.atToken == 0 && p.startFrame == 0)
            #expect(p.deficitPerLetter.isFinite)
        }
        #expect(stats.completions.isEmpty)
    }

    /// A branch that forks inside a partial match the main reading already
    /// spelled ("▁h" of "▁hey") reports the whole prefix, not only its own part.
    @Test func aPartialsPrefixIsTheWholeMatchWhereverItForked() {
        let trie = BiasTrie(phrases: ["hey jarvis"])
        func node(_ pieces: [String]) -> Int? {
            var n = BiasTrie.root
            for p in pieces { guard let m = trie.walk(n, Array(p.unicodeScalars)) else { return nil }; n = m }
            return n
        }
        #expect(node(["\u{2581}h", "e", "y"]).map(trie.prefix(at:)) == "hey")
        #expect(node(["\u{2581}hey", "\u{2581}j", "ar"]).map(trie.prefix(at:)) == "hey jar")
        #expect(node(["\u{2581}hey", "\u{2581}j", "ar", "v", "is"]).flatMap(trie.phrase(at:)) == "hey jarvis")
    }

    @Test func endOfUtteranceStopsTheChunkLikeTheReference() throws {
        let L = lex, b = blank
        let m = ScriptedModel(blank: b) { f, _, here in
            if here { return [b: 10] }
            switch f {
            case 0: return [L.id("\u{2581}open"): 9, b: 1]
            case 1: return [L.id("<EOU>"): 9, b: 1]
            default: return [L.id("\u{2581}good"): 9, b: 1]
            }
        }
        let d = try BiasedGreedyDecoder(model: m, vocabulary: lex.vocab, maxSymbolsPerFrame: 2)
        try d.reset(context: nil)
        #expect(try d.decode([0, 1, 2]))
        #expect(lex.text(d.tokens) == "open")                // frame 2 not decoded
    }

    @Test func maxSymbolsPerFrameIsHonoured() throws {
        let L = lex, b = blank
        let m = ScriptedModel(blank: b) { _, _, _ in [L.id("\u{2581}so"): 9, b: 1] }   // never blank
        let (t1, _) = try decode(lex, m, frames: 1, phrases: [], weight: 0, maxSymbols: 2)
        #expect(t1 == "so so")
        let (t3, _) = try decode(lex, ScriptedModel(blank: b) { _, _, _ in [L.id("\u{2581}so"): 9, b: 1] },
                                 frames: 1, phrases: [], weight: 0, maxSymbols: 3)
        #expect(t3 == "so so so")
    }

    @Test func thePredictionNetworkRunsOncePerEmission() throws {
        let m = safari()
        _ = try decode(lex, m, frames: 6, phrases: [], weight: 0)
        #expect(m.advances == 3)                              // ▁open ▁so ▁far: no run after a blank
    }

    @Test func aBranchThatSpellsTheMainPathIsMerged() throws {
        // Both "▁so" (main) and "▁sa" (branch) are followed, but the phrase
        // "so far" is what main itself spells: branch from "▁sa" fails, and a
        // phrase main emits by itself needs no branch at all.
        let (text, stats) = try decode(lex, safari(), frames: 6, phrases: ["so far"], weight: 4.5)
        #expect(text == "open so far")
        #expect(stats.accepted == 0)
    }

    @Test func aSpecialTokenBreaksAnOpenMatch() throws {
        let L = lex, b = blank
        // "▁h" <unk> "e" "y": the special token between them must not let "▁hey" match.
        let m = ScriptedModel(blank: b) { f, last, here in
            if here { return [b: 10] }
            switch (f, last.map { L.pieces[$0]! }) {
            case (0, nil): return [L.id("\u{2581}h"): 9, b: 1]
            case (1, "\u{2581}h"): return [L.id("<unk>"): 9, b: 1]
            case (2, "<unk>"): return [L.id("e"): 8, L.id("y"): 7.9, b: 1]
            default: return [b: 9]
            }
        }
        let (text, stats) = try decode(lex, m, frames: 4, phrases: ["hey"], weight: 9)
        #expect(stats.forks == 0)
        #expect(text.contains("<unk>"))
    }

    @Test func trieMatchesEverySegmentationAndCountsDistinctPhrases() {
        let t = BiasTrie(phrases: ["Hey  JARVIS", "hey jarvis", "safari", "", "  "])
        #expect(t.count == 2)
        let form = TransducerVocabulary.pieceForm("hey jarvis")
        #expect(String(String.UnicodeScalarView(form)) == "\u{2581}hey\u{2581}jarvis")
        // "▁hey" + "▁j" + "ar" + "vis" and "▁he" + "y" + "▁jarvis" reach the same node.
        func spell(_ ps: [String]) -> Int? {
            ps.reduce(Optional(BiasTrie.root)) { n, p in n.flatMap { t.walk($0, Array(p.unicodeScalars)) } }
        }
        let a = spell(["\u{2581}hey", "\u{2581}j", "ar", "vis"]), b = spell(["\u{2581}he", "y", "\u{2581}jarvis"])
        #expect(a != nil && a == b && t.isTerminal(a!))
        #expect(spell(["\u{2581}hex"]) == nil)
        #expect(!t.isTerminal(spell(["\u{2581}hey"])!))
    }

    @Test func theDefaultTranscriberCannotBeBiased() async {
        let r = await CountingTranscriber().setContext(SpeechContext(phrases: ["jarvis"], weightPerToken: 1))
        #expect(r == nil)
    }
}
}

extension OneAtATime {
@Suite struct BiasConfigTests {
    @Test func biasSettingsParseAndReject() {
        let d = AudioDaemonConfig.load(environment: [:])
        #expect(d.sttBiasWeight == nil && d.sttBiasMaxPhrases == 256 && d.sttMaxSymbolsPerFrame == 2)
        let c = AudioDaemonConfig.load(environment: ["JARVIS_AUDIOD_STT_BIAS_WEIGHT": "3",
                                                     "JARVIS_AUDIOD_STT_BIAS_MAX_PHRASES": "10",
                                                     "JARVIS_AUDIOD_STT_MAX_SYMBOLS": "3"])
        #expect(c.sttBiasWeight == 3 && c.sttBiasMaxPhrases == 10 && c.sttMaxSymbolsPerFrame == 3)
        let bad = AudioDaemonConfig.load(environment: ["JARVIS_AUDIOD_STT_BIAS_WEIGHT": "-1",
                                                       "JARVIS_AUDIOD_STT_MAX_SYMBOLS": "0"])
        #expect(bad.sttBiasWeight == nil && bad.sttMaxSymbolsPerFrame == 2)
        #expect(bad.rejected.contains("JARVIS_AUDIOD_STT_BIAS_WEIGHT=-1"))
        // The backend's configure frame overrides the environment.
        let o = d.applying(overrides: ["JARVIS_AUDIOD_STT_BIAS_WEIGHT": "0"], environment: [:])
        #expect(o.sttBiasWeight == 0)
    }

    @Test func calibrationLedgerIsPerDeviceAndLatestWins() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("asrbias-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: nil, device: "mic") == nil)
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "mic", "weight_per_token": 2.0])
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "other", "weight_per_token": 9.0])
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "mic", "weight_per_token": 3.5])
        try "not json\n".data(using: .utf8)!.append(to: dir.appendingPathComponent(BiasCalibrationLedger.name))
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: nil, device: "mic") == 3.5)
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: nil, device: "other") == 9.0)
    }

    @Test func aProfilesOwnCalibrationWinsAndANameOnlyOneIsTheFallback() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("asrbias-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let wide = BiasCalibrationLedger.profile(device: "Pods", uid: "UID-1", transport: "bluetooth", rate: 48_000)
        let narrow = BiasCalibrationLedger.profile(device: "Pods", uid: "UID-1", transport: "bluetooth", rate: 16_000)
        #expect(wide != narrow)                                       // the hands-free link is its own profile
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "Pods", "weight_per_token": 4.0])
        // No record for the profile yet: the name-only one stands.
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: narrow, device: "Pods") == 4.0)
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "Pods", "profile": narrow,
                                                              "weight_per_token": 9.0])
        BiasCalibrationLedger.append(directory: dir, record: ["input_device": "Pods", "weight_per_token": 5.0])
        // The profile's own measurement wins over a later name-only one...
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: narrow, device: "Pods") == 9.0)
        // ...and never answers for another profile of the same device.
        #expect(BiasCalibrationLedger.latestWeight(directory: dir, profile: wide, device: "Pods") == 5.0)
    }

    @Test func aProfileWithoutAUidIsKeyedByAMarkedName() {
        let p = BiasCalibrationLedger.profile(device: "USB Mic", uid: "", transport: "", rate: .nan)
        #expect(p == "name:USB Mic|?|?")
        #expect(BiasCalibrationLedger.profile(device: "USB Mic", uid: "UID-9", transport: "usb", rate: 44_100.4)
                == "UID-9|usb|44100")
    }

    @Test func benchWordsAndContainment() {
        #expect(BiasBench.words("Hey, JARVIS! Open Safari.") == ["hey", "jarvis", "open", "safari"])
        #expect(BiasBench.contains(["hey", "jarvis", "open"], ["hey", "jarvis"]))
        #expect(!BiasBench.contains(["hey"], ["hey", "jarvis"]))
        #expect(!BiasBench.contains(["a"], []))
    }

    #if canImport(AppKit)
    @Test func appEventsHaveTheProtocolShape() {
        let a = AppInfo(name: "Safari", bundleId: "com.apple.Safari", active: true)
        let j = AppEvent.launched(a).json
        #expect(j["type"] as? String == "app_event" && j["event"] as? String == "launched")
        #expect((j["app"] as? [String: Any])?["name"] as? String == "Safari")
        let inv = AppEvent.inventoryChanged(directory: "/Applications").json
        #expect(inv["event"] as? String == "inventory_changed" && inv["directory"] as? String == "/Applications")
    }
    #endif
}
}

extension Data {
    func append(to url: URL) throws {
        let h = try FileHandle(forWritingTo: url)
        h.seekToEndOfFile(); h.write(self); try h.close()
    }
}
