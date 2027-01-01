//  The recogniser's own confidence, carried out of the decode it already ran:
//  each emitted token's log-probability and its step's other top-k tokens,
//  grouped into words with the alternatives the model nearly heard. Scripted
//  joint scores; no model weights, no microphone.

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct RecognitionEvidenceTests {
    // ▁what ▁time ▁is ▁it ▁ti me ▁dock ▁dog <EOU>
    let lex = Lexicon(["\u{2581}what", "\u{2581}time", "\u{2581}is", "\u{2581}it", "\u{2581}ti", "me",
                       "\u{2581}dock", "\u{2581}dog", "<EOU>"])
    var blank: Int { lex.vocab.blank }

    /// "what time is it": the model is sure of three words and torn on the second.
    func script(_ frame: Int, _ last: Int?, _ here: Bool) -> [Int: Float]? {
        guard !here else { return nil }
        switch frame {
        case 0: return [lex.id("\u{2581}what"): 9, lex.id("\u{2581}dock"): 1, blank: 0]
        case 1: return [lex.id("\u{2581}time"): 3, lex.id("\u{2581}dog"): 2.6, lex.id("<EOU>"): 2.5, blank: 0]
        case 2: return [lex.id("\u{2581}is"): 9, blank: 1]
        case 3: return [lex.id("\u{2581}it"): 9, blank: 1]
        default: return nil
        }
    }

    func decoder(alternatives: Int) throws -> BiasedGreedyDecoder<ScriptedModel> {
        let d = try BiasedGreedyDecoder(model: ScriptedModel(blank: blank, rule: script), vocabulary: lex.vocab,
                                        maxSymbolsPerFrame: 2, maxAlternatives: alternatives)
        try d.reset(context: nil)
        try d.decode(Array(0..<5))
        d.finish()
        return d
    }

    @Test func everyEmittedTokenCarriesTheModelsOwnProbabilityAndItsStepsAlternatives() throws {
        let d = try decoder(alternatives: 2)
        #expect(lex.text(d.tokens) == "what time is it")
        #expect(d.evidence.map(\.token) == d.tokens)                       // one record per token, in order
        let second = d.evidence[1]
        // log-softmax of 3 over {3, 2.6, 2.5, 0}
        let z = log(exp(3.0) + exp(2.6) + exp(2.5) + exp(0.0))
        #expect(abs(second.logProb - (3 - z)) < 1e-4)
        // Alternatives: most probable first, never blank or end-of-utterance, at most 2.
        #expect(second.alternatives.map(\.token) == [lex.id("\u{2581}dog")])
        #expect(second.alternatives.allSatisfy { $0.logProb < second.logProb })
    }

    /// A word the context bias chose over the model's own pick is recorded
    /// at the MODEL's probability: the bonus is the bias's, not the evidence.
    @Test func aWordTheBiasChoseIsRecordedAtTheModelsOwnProbability() throws {
        let d = try BiasedGreedyDecoder(model: ScriptedModel(blank: blank, rule: script), vocabulary: lex.vocab,
                                        maxSymbolsPerFrame: 2, maxAlternatives: 2)
        try d.reset(context: BiasContext.make(phrases: ["dog"], weightPerToken: 5, vocabulary: lex.vocab))
        try d.decode(Array(0..<5))
        d.finish()
        #expect(lex.text(d.tokens) == "what dog is it")
        let dog = try #require(d.evidence.first { $0.token == lex.id("\u{2581}dog") })
        let z = log(exp(3.0) + exp(2.6) + exp(2.5) + exp(0.0))
        #expect(abs(dog.logProb - (2.6 - z)) < 1e-4)                         // the model's own, below "time"'s
        #expect(dog.alternatives.map(\.token) == [lex.id("\u{2581}time")])
        #expect(d.evidence.map(\.token) == d.tokens)                          // the winning branch's evidence
    }

    /// Three candidates at one step, two asked for: the two most probable, in order.
    @Test func alternativesAreTheMostProbableFirstAndBounded() throws {
        let rule: (Int, Int?, Bool) -> [Int: Float]? = { frame, _, here in
            guard !here, frame == 0 else { return nil }
            return [self.lex.id("\u{2581}time"): 5, self.lex.id("\u{2581}is"): 1, self.lex.id("\u{2581}dog"): 3,
                    self.lex.id("\u{2581}dock"): 2, self.blank: 0]
        }
        let d = try BiasedGreedyDecoder(model: ScriptedModel(blank: blank, rule: rule), vocabulary: lex.vocab,
                                        maxSymbolsPerFrame: 1, maxAlternatives: 2)
        try d.reset(context: nil)
        try d.decode([0, 1])
        let alts = try #require(d.evidence.first).alternatives
        #expect(alts.map(\.token) == [lex.id("\u{2581}dog"), lex.id("\u{2581}dock")])
        #expect(alts[0].logProb > alts[1].logProb)
    }

    /// An alternative that spells the word heard, or one already given, is not another word.
    @Test func analternativeThatSpellsTheSameWordOrRepeatsIsNotGivenTwice() {
        let ev = [TokenEvidence(token: lex.id("\u{2581}time"), logProb: log(0.5), alternatives: [
            TokenAlternative(token: lex.id("\u{2581}dog"), logProb: log(0.3)),
            TokenAlternative(token: lex.id("\u{2581}time"), logProb: log(0.2)),
            TokenAlternative(token: lex.id("\u{2581}dog"), logProb: log(0.1))])]
        let r = RecognitionEvidence.make(evidence: ev, vocabulary: lex.vocab) { lex.text($0) }
        #expect(r.words[0].alternatives.map(\.text) == ["dog"])
    }

    @Test func noAlternativesAreKeptWhenNoneAreAsked() throws {
        #expect(try decoder(alternatives: 0).evidence.allSatisfy { $0.alternatives.isEmpty })
    }

    @Test func theUtteranceIsGivenWordByWordWithWhatTheModelNearlyHeard() throws {
        let d = try decoder(alternatives: 3)
        let r = RecognitionEvidence.make(evidence: d.evidence, vocabulary: lex.vocab) { lex.text($0) }
        #expect(r.words.map(\.text) == ["what", "time", "is", "it"])
        let time = r.words[1]
        #expect(time.confidence < 0.6 && r.words[0].confidence > 0.99)
        #expect(time.alternatives.map(\.text) == ["dog"] && time.alternatives[0].deltaLogProb < 0)
        #expect(abs(r.minWordConfidence - time.confidence) < 1e-9)
        #expect(r.confidence < 1 && r.confidence > r.minWordConfidence)
    }

    @Test func aWordOfSeveralPiecesIsOneWordJudgedByItsWeakestPiece() throws {
        let ev = [TokenEvidence(token: lex.id("\u{2581}ti"), logProb: log(0.9), alternatives: []),
                  TokenEvidence(token: lex.id("me"), logProb: log(0.4),
                                alternatives: [TokenAlternative(token: lex.id("\u{2581}it"), logProb: log(0.3))])]
        let r = RecognitionEvidence.make(evidence: ev, vocabulary: lex.vocab) { lex.text($0) }
        #expect(r.words.count == 1 && r.words[0].text == "time")
        #expect(abs(r.words[0].confidence - 0.4) < 1e-9)
        #expect(abs(r.words[0].meanConfidence - sqrt(0.9 * 0.4)) < 1e-9)
        #expect(r.words[0].alternatives.map(\.text) == ["ti it"])
    }

    @Test func nothingHeardIsFullConfidenceInNoWords() {
        let r = RecognitionEvidence.make(evidence: [], vocabulary: lex.vocab) { lex.text($0) }
        #expect(r.words.isEmpty && r.confidence == 1 && r.minWordConfidence == 1)
    }

    @Test func theTurnCarriesItAcrossTheBoundaryUnderItsOwnKey() throws {
        let r = RecognitionEvidence(words: [.init(text: "time", confidence: 0.5, meanConfidence: 0.5,
                                                  alternatives: [.init(text: "dog", deltaLogProb: -0.4)])],
                                    confidence: 0.8, minWordConfidence: 0.5)
        let turn = TurnEnd(utteranceId: "u1", text: "what time is it", speechMs: 900, reason: "max_silence",
                           turnProbability: nil, overlappedPlayback: false, recognition: r)
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(turn)) as? [String: Any]
        let rec = try #require(json?["recognition"] as? [String: Any])
        #expect(rec["min_word_confidence"] as? Double == 0.5)
        let words = try #require(rec["words"] as? [[String: Any]])
        #expect(words[0]["mean_confidence"] as? Double == 0.5)
        #expect(((words[0]["alternatives"] as? [[String: Any]])?.first?["delta_log_prob"] as? Double) == -0.4)
    }
}
}
