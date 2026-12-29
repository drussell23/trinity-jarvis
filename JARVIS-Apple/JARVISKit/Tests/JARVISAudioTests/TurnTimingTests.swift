//  End of turn learned from the speaker's own pauses (TurnTiming.swift), on
//  the offline graph with synthetic pause patterns — no Daniel, no hardware.

import Foundation
import Testing
@testable import JARVISAudio

/// A speaker who talks in voiced bursts with given gaps: [(start s, end s)].
struct ScriptedVoice: RoomVoice {
    var spans: [(Double, Double)]
    var amplitude: Float = 0.1
    func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
        for i in 0..<count {
            let t = Double(frame + Int64(i)) / rate
            guard let s = spans.first(where: { t >= $0.0 && t < $0.1 }) else { dst[i] = 0; continue }
            let u = t - s.0
            var v = 0.0
            for h in 1...5 { v += sin(2 * .pi * 140 * Double(h) * u + Double(h)) / Double(h) }
            dst[i] = amplitude * Float((0.55 + 0.45 * sin(2 * .pi * 4 * u)) * v / 2.3)
        }
    }
}

extension OneAtATime {
@Suite struct TurnTimingUnitTests {
    @Test func nothingLearnedIsTheConfiguredBehaviour() {
        let t = TurnTiming(k: 4, minObservations: 4)
        #expect(t.pauseBound == nil)
        #expect(t.endsEarly(0.5, configured: 0.5) && !t.endsEarly(0.49, configured: 0.5))
        #expect(t.continuationWindow(maxSilenceSeconds: 2) == 2)         // the operator's longest pause
    }

    @Test func pausesAndAnswersTheSpeakerWentOnAfterAreLearned() {
        var t = TurnTiming(k: 4, minObservations: 4)
        for p in [0.6, 0.7, 0.65, 0.75] { t.observe(pause: p) }
        let b = try! #require(t.pauseBound)
        #expect(b > 0.75 && b < 2)                                         // mean + 4 deviations
        #expect(t.continuationWindow(maxSilenceSeconds: 2) == b)
        #expect(t.continuationWindow(maxSilenceSeconds: 0.5) == 0.5)      // never past the configured bound
        for p in [0.92, 0.9, 0.91, 0.93] { t.observe(continuationAfter: 0.7, firstAnswer: p) }
        #expect(t.continuations == 4 && t.wentOn.observations == 4)
        // Only one outcome learned: the one-sided margin above it.
        #expect(!t.endsEarly(0.93, configured: 0.5))                       // Smart Turn was wrong at these
        #expect(t.endsEarly(0.999, configured: 0.5) == (t.earlyEndBar(configured: 0.5)! < 0.999))
        // An end Smart Turn was not asked about teaches the pause only.
        t.observe(continuationAfter: 0.8, firstAnswer: nil)
        #expect(t.wentOn.observations == 4 && t.pause.observations == 9)
        t.observe(pause: -1); t.observe(pause: .nan)
        t.observe(wentOnAt: 1.5); t.observe(wentOnAt: .nan); t.observe(finishedAt: -0.1)   // not probabilities
        #expect(t.pause.observations == 9 && t.wentOn.observations == 4 && t.finished.observations == 0)
    }

    /// The fault: the bar was learned from ends the speaker continued and
    /// from nothing else, so it could only rise.
    @Test func theBarComesDownWhenFinishedTurnsAreLearned() {
        var t = TurnTiming(k: 4, minObservations: 4)
        for p in [0.6, 0.7, 0.65, 0.75] { t.observe(continuationAfter: 0.7, firstAnswer: p) }
        let oneSided = try! #require(t.earlyEndBar(configured: 0.5))
        #expect(oneSided > 0.75 && !t.endsEarly(0.85, configured: 0.5))    // 0.85 no longer ends a turn
        // Turns that were over, answered 0.9 and above.
        for p in [0.9, 0.95, 0.92, 0.97] { t.observe(finishedAt: p) }
        let bar = try! #require(t.earlyEndBar(configured: 0.5))
        #expect(bar < oneSided && bar > 0.675 && bar < 0.935)              // between the two means
        #expect(t.endsEarly(0.85, configured: 0.5) && !t.endsEarly(0.7, configured: 0.5))
        // Equally many deviations from each mean.
        let on = t.wentOn, done = t.finished
        #expect(abs((bar - on.mean!) / on.deviation - (done.mean! - bar) / done.deviation) < 1e-9)
    }

    /// Answers kept open are learned too, so the bar can lie BELOW the
    /// configured probability for a speaker whose finished turns score low.
    @Test func aSpeakerWhoseFinishedTurnsScoreLowEndsBelowTheConfiguredProbability() {
        var t = TurnTiming(k: 4, minObservations: 4)
        for p in [0.05, 0.1, 0.08, 0.12] { t.observe(wentOnAt: p) }        // mid-sentence pauses
        for p in [0.4, 0.45, 0.38, 0.42] { t.observe(finishedAt: p) }      // the ends that waited out the silence
        let bar = try! #require(t.earlyEndBar(configured: 0.5))
        #expect(bar > 0.0875 && bar < 0.4125 && bar < 0.5)
        #expect(t.endsEarly(0.4, configured: 0.5) && !t.endsEarly(0.1, configured: 0.5))
        #expect(t.endsAfterPause(0.4, configured: 0.5) && !t.endsAfterPause(0.1, configured: 0.5))
        #expect(t.snapshot(configured: 0.5)["early_end_bar"] == bar)
    }

    @Test func aModelThatDoesNotSeparateNeverEndsEarly() {
        var t = TurnTiming(k: 4, minObservations: 4)
        for _ in 0..<4 { t.observe(wentOnAt: 0.9); t.observe(finishedAt: 0.9) }
        #expect(t.earlyEndBar(configured: 0.5) == nil && !t.endsEarly(1.0, configured: 0.5))
        // Past the speaker's longest pause the configured probability decides.
        #expect(t.endsAfterPause(0.5, configured: 0.5) && !t.endsAfterPause(0.49, configured: 0.5))
        // No spread at all, but separated: the midpoint.
        var u = TurnTiming(k: 4, minObservations: 4)
        for _ in 0..<4 { u.observe(wentOnAt: 0.2); u.observe(finishedAt: 0.8) }
        #expect(u.earlyEndBar(configured: 0.5) == 0.5)
        // Before the bar is learned, past the pause: the configured probability.
        #expect(TurnTiming(k: 4, minObservations: 4).endsAfterPause(0.5, configured: 0.5))
    }

    @Test func whatIsLearnedIsKeptAcrossBoots() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("turn-timing-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let config = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        #expect(TurnTimingStore.load(directory: dir, config: config) == nil)          // nothing kept
        var t = TurnTiming(config: config)
        #expect(TurnTimingStore.save(t, directory: dir))                               // nothing learned: nothing written
        #expect(!FileManager.default.fileExists(atPath: TurnTimingStore.url(directory: dir).path))
        for p in [0.6, 0.7, 0.65, 0.75] { t.observe(pause: p); t.observe(wentOnAt: p / 2); t.observe(finishedAt: p + 0.2) }
        #expect(TurnTimingStore.save(t, directory: dir))
        // A boot with other settings: the statistics are the speaker's, the settings the operator's.
        let other = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_K": "2"])
        var r = try #require(TurnTimingStore.load(directory: dir, config: other))
        #expect(r.k == 2 && r.continuations == 0)
        // (Through JSON text: equal to the last few bits, not bit for bit.)
        #expect(abs(r.pause.mean! - t.pause.mean!) < 1e-12 && abs(r.pause.deviation - t.pause.deviation) < 1e-12)
        #expect(r.pause.observations == 4 && r.wentOn.observations == 4 && r.finished.observations == 4)
        #expect(abs(r.earlyEndBar(configured: 0.5)! - t.earlyEndBar(configured: 0.5)!) < 1e-12)
        #expect(r.pauseBound! < t.pauseBound!)                                          // the smaller margin
        r.observe(pause: 0.7)                                                           // and it goes on learning
        #expect(r.pause.observations == 5)
        // A file that is not this schema, or holds what cannot be a pause or a probability, is not believed.
        try Data(#"{"schema":"turn_timing.0","learned":{}}"#.utf8).write(to: TurnTimingStore.url(directory: dir))
        #expect(TurnTimingStore.load(directory: dir, config: config) == nil)
        try Data(#"{"schema":"turn_timing.1","learned":{"pause":{"mean":-1,"deviation":0.1,"observations":9},"went_on":{"mean":1.4,"deviation":0.1,"observations":9},"finished":{"mean":0.8,"deviation":0.05,"observations":9}}}"#.utf8)
            .write(to: TurnTimingStore.url(directory: dir))
        let partial = try #require(TurnTimingStore.load(directory: dir, config: config))
        #expect(partial.pause.observations == 0 && partial.wentOn.observations == 0 && partial.finished.observations == 9)
        try Data("not json".utf8).write(to: TurnTimingStore.url(directory: dir))
        #expect(TurnTimingStore.load(directory: dir, config: config) == nil)
    }

    @Test func marginAndObservationsAreConfiguration() {
        let c = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_K": "1",
                                                     "JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS": "2"])
        var t = TurnTiming(config: c)
        #expect(t.k == 1 && t.minObservations == 2)
        t.observe(pause: 0.5); t.observe(pause: 0.7)
        #expect(abs(t.pauseBound! - (0.6 + 1 * 0.1)) < 1e-12)
        let d = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        #expect(d.turnK == 4 && d.turnMinObservations == 4)
        let bad = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS": "1"])
        #expect(bad.turnMinObservations == 4 && bad.rejected.contains("JARVIS_AUDIOD_TURN_MIN_OBSERVATIONS=1"))
    }
}
}

extension OneAtATime {
@Suite(.serialized) struct TurnTimingEarsTests {
    final class Box: @unchecked Sendable {
        private let l = NSLock()
        private var items: [EarEvent] = []
        func add(_ e: EarEvent) { l.lock(); items.append(e); l.unlock() }
        var all: [EarEvent] { l.lock(); defer { l.unlock() }; return items }
        var starts: [SpeechStart] { all.compactMap { if case .speechStart(let s) = $0 { return s }; return nil } }
        var ends: [TurnEnd] { all.compactMap { if case .turnEnd(let t) = $0 { return t }; return nil } }
    }

    func run(_ voice: RoomVoice, seconds: Double, env: [String: String] = [:],
             turn: TurnCompletionModel = FixedTurn(probability: 0.9)) async throws -> (Box, Ears) {
        let h = try Harness(voice: voice)
        var e = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_PROBE_SILENCE_MS": "200", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "1500"]
        e.merge(env) { _, b in b }
        let ears = Ears(config: AudioDaemonConfig.load(environment: e), vad: EnergyVAD(), turn: turn,
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring,
                        echo: MouthReference(mouth: h.mouth))
        let box = Box()
        let task = Task { for await ev in await ears.events { box.add(ev) } }
        for _ in 0..<Int(seconds / 0.064) { h.render(seconds: 0.064); await ears.step() }
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        return (box, ears)
    }

    /// The next turn's pre-roll never re-transcribes the turn just ended.
    @Test func aNewTurnStartsNoEarlierThanTheLastOneEnded() async throws {
        // A 0.6 s gap: past a 0.3 s maximum silence (so not a continuation)
        // but well inside the pre-roll, which would otherwise reach back
        // into the first turn's last words.
        let (box, _) = try await run(ScriptedVoice(spans: [(0.5, 1.5), (2.1, 3.1)]), seconds: 5,
                                     env: ["JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "300"], turn: FixedTurn(probability: 0.1))
        let ends = box.ends, starts = box.starts
        #expect(ends.count == 2 && starts.count == 2)
        #expect(starts[1].continues == nil && ends[1].continues == nil)
        func startS(_ i: Int, at onset: Double) -> Double {
            onset - (starts[i].preRollMs - (starts[i].onsetDelayMs ?? 0)) / 1000
        }
        let firstEnd = startS(0, at: 0.5) + ends[0].speechMs / 1000
        let secondStart = startS(1, at: 2.1)
        let quantum = 480.0 / 48_000                                  // the harness's render step
        #expect(secondStart >= firstEnd - quantum, "second turn starts at \(secondStart) s, first ended \(firstEnd) s")
        #expect(2.1 - secondStart < starts[0].preRollMs / 1000)       // its pre-roll was cut at the end
    }

    /// The same speech with continuation switched off (a session that reads
    /// separate lines): no turn runs on from the one before.
    @Test func withContinuationOffNoTurnContinuesAnother() async throws {
        var spans: [(Double, Double)] = []
        var t = 0.5
        for _ in 0..<9 { spans.append((t, t + 1.0)); spans.append((t + 1.7, t + 2.5)); t += 5.0 }
        let (box, _) = try await run(ScriptedVoice(spans: spans), seconds: t,
                                     env: ["JARVIS_AUDIOD_TURN_CONTINUATION": "false"])
        #expect(!box.ends.isEmpty && box.ends.allSatisfy { $0.continues == nil })
        let on = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        #expect(on.turnContinuation && on.turnTimingPersist)            // live behaviour is the default
        let off = on.applying(overrides: ["JARVIS_AUDIOD_TURN_CONTINUATION": "false",
                                          "JARVIS_AUDIOD_TURN_TIMING_PERSIST": "false"],
                              environment: ["HOME": "/tmp"])
        #expect(!off.turnContinuation && !off.turnTimingPersist)        // a client's configure turns both off
        // What a session that is not the speaker's conversation taught is not kept.
        let (_, ears) = try await run(ScriptedVoice(spans: spans), seconds: t)
        let taught = await ears.turnTiming
        #expect(AudioDaemon.keepsTurnTiming(taught, mode: .live, config: on, kept: nil))
        #expect(!AudioDaemon.keepsTurnTiming(taught, mode: .live, config: off, kept: nil))
        #expect(!AudioDaemon.keepsTurnTiming(taught, mode: .offline, config: on, kept: nil))
        #expect(!AudioDaemon.keepsTurnTiming(taught, mode: .live, config: on, kept: taught))
    }

    /// A speaker who pauses mid-sentence while Smart Turn is over-confident:
    /// the fragments are merged (`continues`), the pauses and Smart Turn's
    /// false ends are learned, and later sentences with the same pause are
    /// no longer cut.
    @Test func midSentencePausesAreLearnedAndStopCuttingTurns() async throws {
        var spans: [(Double, Double)] = []
        var t = 0.5
        for _ in 0..<9 {                        // "open a new tab on my chrome … to my gmail account"
            spans.append((t, t + 1.0)); spans.append((t + 1.7, t + 2.5)); t += 5.0
        }
        let (box, ears) = try await run(ScriptedVoice(spans: spans), seconds: t)
        let ends = box.ends
        let merged = ends.filter { $0.continues != nil }
        #expect(!merged.isEmpty)                                          // fragments were repaired
        // Every merged turn's audio starts at the fragment's start.
        for m in merged {
            let frag = try #require(ends.first { $0.utteranceId == m.continues })
            #expect(m.speechMs > frag.speechMs + 700)
        }
        let timing = await ears.turnTiming
        #expect(timing.continuations >= timing.minObservations && timing.wentOn.observations >= timing.minObservations)
        #expect((timing.pauseBound ?? 0) >= 0.6)
        // The last sentences: one turn each, ended after the learned pause.
        let tail = Array(ends.suffix(3))
        #expect(tail.allSatisfy { $0.continues == nil && $0.reason == "model_after_pause" }, "\(ends.map { ($0.reason, $0.continues != nil) })")
        #expect(tail.allSatisfy { $0.speechMs > 2400 })                  // both bursts in one turn
    }

    /// A Smart Turn that says "incomplete" keeps the turn open to the
    /// configured maximum silence, as before.
    @Test func anIncompleteVerdictWaitsForTheMaximumSilence() async throws {
        let (box, _) = try await run(ScriptedVoice(spans: [(0.5, 1.5)]), seconds: 4, turn: FixedTurn(probability: 0.1))
        #expect(box.ends.map(\.reason) == ["max_silence"])
    }

    /// A model that tells this speaker's finished turns from pauses, where
    /// the finished ones score BELOW the configured probability: every turn
    /// first waits out the maximum silence; once both outcomes are learned
    /// the turns end at the first probe.
    @Test func finishedTurnsThatScoredLowStopWaitingOutTheMaximumSilence() async throws {
        var spans: [(Double, Double)] = []
        var t = 0.5
        for _ in 0..<8 { spans.append((t, t + 1.0)); spans.append((t + 1.5, t + 2.3)); t += 6.0 }
        // The answer follows the audio: low after the first burst (the
        // speaker goes on), middling (under 0.5) after the second.
        let (box, ears) = try await run(ScriptedVoice(spans: spans), seconds: t,
                                        env: ["JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "1000"], turn: BurstCountingTurn())
        let ends = box.ends
        #expect(ends.count == 8 && ends.allSatisfy { $0.continues == nil }, "\(ends.map { ($0.reason, $0.continues != nil) })")
        #expect(ends.prefix(4).allSatisfy { $0.reason == "max_silence" })
        #expect(ends.suffix(2).allSatisfy { $0.reason == "model" && ($0.endpointWaitMs ?? 9999) < 400 },
                "\(ends.map { ($0.reason, $0.endpointWaitMs ?? -1) })")
        let timing = await ears.turnTiming
        #expect(timing.finished.observations >= timing.minObservations && timing.wentOn.observations >= timing.minObservations)
        let bar = try #require(timing.earlyEndBar(configured: 0.5))
        #expect(bar > 0.1 && bar < 0.4)
    }
}
}

/// Answers by how much was said: one burst (the speaker is mid-request) low,
/// two bursts (the request is whole) middling.
struct BurstCountingTurn: TurnCompletionModel {
    let inputSeconds: Double = 8
    func completionProbability(_ audio: [Float]) async throws -> Float {
        var bursts = 0, quiet = 0, loud = false
        let hop = 160                                    // 10 ms at 16 kHz
        var i = 0
        while i + hop <= audio.count {
            var e: Float = 0
            for j in i..<(i + hop) { e += audio[j] * audio[j] }
            if e / Float(hop) > 1e-5 {
                if !loud && quiet >= 20 || (!loud && bursts == 0) { bursts += 1 }
                loud = true; quiet = 0
            } else { quiet += 1; if quiet >= 20 { loud = false } }
            i += hop
        }
        return bursts >= 2 ? 0.4 : 0.1
    }
}

// MARK: - a line withdrawn before it began (AudioDaemon.withdraw)

extension OneAtATime {
struct WithdrawnLineTests {
    typealias R = AudioDaemon.SpeakRequest

    @Test func aWaitingLineIsWithdrawnAndReportedStopped() {
        var q = [R(requestId: "a#1", text: "One.", arrived: 0), R(requestId: "b#1", text: "Two.", arrived: 0),
                 R(requestId: "a#1", text: "One again.", arrived: 0)]
        let events = AudioDaemon.withdraw("a#1", from: &q, reason: "superseded_by_newer_turn")
        #expect(q.map(\.requestId) == ["b#1"])                              // the other line stays, in order
        #expect(events.count == 2)
        for e in events {
            #expect(e["type"] as? String == "speech_stopped")
            #expect(e["request_id"] as? String == "a#1")
            #expect(e["reason"] as? String == "superseded_by_newer_turn")
            #expect(e["queued"] as? Bool == true)
        }
    }

    @Test func aWaitingCueIsReportedDroppedNotStopped() {
        var q = [R(requestId: "cue-x", text: "", arrived: 0, cue: true)]
        let events = AudioDaemon.withdraw("cue-x", from: &q, reason: "r")
        #expect(q.isEmpty)
        #expect(events.count == 1 && events[0]["type"] as? String == "cue_dropped")
        #expect(events[0]["queued"] == nil)
    }

    @Test func nothingWaitingMeansNothingReported() {
        var q = [R(requestId: "b#1", text: "Two.", arrived: 0)]
        #expect(AudioDaemon.withdraw("a#1", from: &q, reason: "r").isEmpty)
        #expect(q.count == 1)
    }
}
}
