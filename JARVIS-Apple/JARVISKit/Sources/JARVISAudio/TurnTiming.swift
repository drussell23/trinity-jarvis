//  TurnTiming.swift
//  JARVISAudio
//
//  When is a turn over? Learned from this speaker, not fixed.
//
//  WHAT WENT WRONG
//  ---------------
//  Smart Turn was asked after `JARVIS_AUDIOD_TURN_PROBE_SILENCE_MS` (200 ms)
//  of silence and a probability ≥ `JARVIS_AUDIOD_TURN_COMPLETE_P` (0.5) ended
//  the turn there. A syntactically complete PREFIX ("jarvis can you go to my
//  gmail") scores high, so a natural pause inside a longer request ended it:
//  JARVIS answered fragments. And the next onset's pre-roll (up to the 3 s
//  ceiling) reached back INTO the turn just ended, so the next turn
//  re-transcribed its tail ("…on my google chrome" / "my google chrome to my
//  gmail account").
//
//  The first repair learned Smart Turn's calibration from ONE side only: the
//  probabilities of ends the speaker then continued. Two faults followed
//  (2026-11-14: 17 of 42 timed turns waited out the whole maximum silence):
//  * Only an answer that had ENDED a turn was ever recorded, i.e. only
//    answers already above the bar. A statistic of values above a bar, with
//    a margin added, is a higher bar: it could only rise, and nothing the
//    speaker did could lower it. Ends that were right taught nothing.
//  * What was learned lived in the process. Every boot began again from the
//    configured behaviour, one probe and then the full maximum silence.
//
//  WHAT IS LEARNED
//  ---------------
//  * The speaker's within-turn pauses: every silence inside an utterance
//    that ended with the speaker resuming (and every gap a continuation
//    bridged) is one observation of a pause that was NOT the end. Their
//    mean + k·deviation (Jacobson/Karels, the repo's margin k) is the longest
//    pause this speaker makes inside a turn: `pauseBound`.
//  * Smart Turn's FIRST answer (at the probe silence), for this speaker, in
//    both outcomes, every answer and not only the ones that ended a turn:
//    `wentOn`   - the speaker spoke again: inside the turn after an answer
//                 that kept it open, or after an end (a continuation);
//    `finished` - the turn was over: the next thing said was a new turn.
//    The bar for ending at the first probe (`earlyEndBar`) lies between the
//    two, as many of each one's deviations from its mean: it moves down as
//    well as up. If the answers of finished turns are no higher than those
//    of turns that went on, the model does not tell them apart for this
//    speaker and never ends a turn early; the pause decides.
//    With only `wentOn` learned the bar is the earlier one-sided margin; with
//    neither, the configured probability.
//  * A lower "complete" waits until the silence exceeds `pauseBound` and is
//    asked again there; past the speaker's longest pause the silence is
//    itself evidence, so that answer needs no more than the lower of the
//    configured probability and the learned bar (`endsAfterPause`).
//  * A turn that resumes within the continuation window (`pauseBound`, or the
//    configured maximum silence before anything is learned — the operator's
//    own statement of the longest pause inside a turn) after the last one
//    ended, with Daniel silent in between, CONTINUES it: one utterance from
//    the earlier start, reported with `continues`, which the backend uses to
//    supersede the fragment's command. Any other onset starts no earlier than
//    the last turn's end.
//  Before anything is learned the behaviour is exactly the configured one.
//  What is learned is the speaker's and is kept (`TurnTimingStore`) in the
//  daemon's runtime directory: a boot starts from it.

import Foundation

public struct TurnTiming: Sendable, Equatable {
    /// Within-turn pauses, seconds.
    public private(set) var pause: JacobsonKarels
    /// Smart Turn's first answer where the speaker then spoke again.
    public private(set) var wentOn: JacobsonKarels
    /// Smart Turn's first answer where the turn was over.
    public private(set) var finished: JacobsonKarels
    /// Ends the speaker continued, this process.
    public private(set) var continuations = 0
    /// Deviations of margin (`JARVIS_AUDIOD_DOUBLETALK_K`'s convention, own
    /// setting `JARVIS_AUDIOD_TURN_K`) and observations before a statistic is believed.
    public var k: Double
    public var minObservations: Int

    public init(k: Double, minObservations: Int) {
        self.k = k
        self.minObservations = max(2, minObservations)
        pause = JacobsonKarels(warmup: self.minObservations)
        wentOn = JacobsonKarels(warmup: self.minObservations)
        finished = JacobsonKarels(warmup: self.minObservations)
    }

    public init(config c: AudioDaemonConfig) { self.init(k: c.turnK, minObservations: c.turnMinObservations) }

    /// Keep what was learned; take new settings.
    public mutating func update(config c: AudioDaemonConfig) {
        k = c.turnK
        minObservations = max(2, c.turnMinObservations)
    }

    /// A statistic once it has enough observations to be believed.
    private func believed(_ s: JacobsonKarels) -> (mean: Double, deviation: Double)? {
        guard s.observations >= minObservations, let m = s.mean else { return nil }
        return (m, s.deviation)
    }

    /// The longest pause the speaker makes inside a turn, seconds (nil until learned).
    public var pauseBound: Double? { believed(pause).map { $0.mean + k * $0.deviation } }

    /// Smart Turn probability a first answer must exceed to end the turn
    /// there; nil when the model's answers do not separate turns that were
    /// over from turns that went on (it then never ends one early).
    public func earlyEndBar(configured p: Double) -> Double? {
        guard let on = believed(wentOn) else { return p }
        guard let done = believed(finished) else { return max(p, on.mean + k * on.deviation) }
        guard done.mean > on.mean else { return nil }
        // Equally many deviations from each mean: the point both outcomes
        // are equally far from, each measured by its own spread.
        let spread = on.deviation + done.deviation
        guard spread > 0 else { return (on.mean + done.mean) / 2 }
        return (on.mean * done.deviation + done.mean * on.deviation) / spread
    }

    /// Does Smart Turn's `p` end the turn at the first probe? At or above the
    /// configured p until its answers are learned; then strictly above their
    /// bar (a probability no higher than ones that were wrong does not
    /// separate).
    public func endsEarly(_ p: Double, configured: Double) -> Bool {
        guard believed(wentOn) != nil else { return p >= configured }
        guard let bar = earlyEndBar(configured: configured) else { return false }
        return p > bar
    }

    /// Does `p`, asked again past the speaker's longest pause, end the turn?
    /// The silence has outlasted every pause this speaker makes: the answer
    /// needs the configured probability at most, and less where finished
    /// turns are learned to score lower for this speaker.
    public func endsAfterPause(_ p: Double, configured: Double) -> Bool {
        p >= min(configured, earlyEndBar(configured: configured) ?? configured)
    }

    /// How long after a turn's last speech a resumption continues it, seconds.
    public func continuationWindow(maxSilenceSeconds: Double) -> Double {
        min(maxSilenceSeconds, pauseBound ?? maxSilenceSeconds)
    }

    public mutating func observe(pause seconds: Double) {
        guard seconds.isFinite, seconds > 0 else { return }
        pause.observe(seconds)
    }

    private static func probability(_ p: Double?) -> Double? {
        guard let p, p.isFinite, p >= 0, p <= 1 else { return nil }
        return p
    }

    /// Smart Turn's first answer in a silence the speaker then spoke through,
    /// inside the turn.
    public mutating func observe(wentOnAt probability: Double?) {
        if let p = Self.probability(probability) { wentOn.observe(p) }
    }

    /// The last turn ended (its first answer `firstAnswer`; nil: Smart Turn
    /// was not asked) and the speaker continued after `gap` seconds.
    public mutating func observe(continuationAfter gap: Double, firstAnswer: Double?) {
        continuations += 1
        observe(pause: gap)
        observe(wentOnAt: firstAnswer)
    }

    /// The last turn was over: what was said next began a new one.
    public mutating func observe(finishedAt probability: Double?) {
        if let p = Self.probability(probability) { finished.observe(p) }
    }

    /// What is learned, for the daemon's status and each turn's report.
    public func snapshot(configured p: Double? = nil) -> [String: Double] {
        var j: [String: Double] = ["continuations": Double(continuations), "k": k,
                                   "pauses": Double(pause.observations),
                                   "went_on": Double(wentOn.observations), "finished": Double(finished.observations)]
        if let m = pause.mean { j["pause_mean_ms"] = m * 1000; j["pause_dev_ms"] = pause.deviation * 1000 }
        if let b = pauseBound { j["pause_bound_ms"] = b * 1000 }
        if let m = wentOn.mean { j["went_on_p_mean"] = m; j["went_on_p_dev"] = wentOn.deviation }
        if let m = finished.mean { j["finished_p_mean"] = m; j["finished_p_dev"] = finished.deviation }
        if let p, let bar = earlyEndBar(configured: p) { j["early_end_bar"] = bar }
        return j
    }

    // MARK: kept across boots

    private static func record(_ s: JacobsonKarels) -> [String: Double]? {
        guard let m = s.mean else { return nil }
        return ["mean": m, "deviation": s.deviation, "observations": Double(s.observations)]
    }

    private static func statistic(_ any: Any?, valid: (Double) -> Bool) -> JacobsonKarels? {
        guard let o = any as? [String: Any], let m = o["mean"] as? Double, let d = o["deviation"] as? Double,
              let n = o["observations"] as? Double, m.isFinite, d.isFinite, d >= 0, n.isFinite, n >= 1, valid(m) else { return nil }
        return JacobsonKarels(mean: m, deviation: d, observations: Int(n))
    }

    /// The learned statistics (not the settings: those are configuration).
    public var learned: [String: Any] {
        var j: [String: Any] = [:]
        if let r = Self.record(pause) { j["pause"] = r }
        if let r = Self.record(wentOn) { j["went_on"] = r }
        if let r = Self.record(finished) { j["finished"] = r }
        return j
    }

    /// Take statistics kept earlier; one that does not read as what it is
    /// (a pause that is not a positive duration, an answer that is not a
    /// probability) is left to be learned again.
    public mutating func restore(learned j: [String: Any]) {
        if let s = Self.statistic(j["pause"], valid: { $0 > 0 }) { pause = s }
        if let s = Self.statistic(j["went_on"], valid: { $0 >= 0 && $0 <= 1 }) { wentOn = s }
        if let s = Self.statistic(j["finished"], valid: { $0 >= 0 && $0 <= 1 }) { finished = s }
    }
}

/// The speaker's learned turn timing in the daemon's runtime directory
/// (`turn_timing.json`, schema `turn_timing.1`): written whole and atomically
/// when a turn ends, read once when the daemon starts.
public enum TurnTimingStore {
    public static let name = "turn_timing.json"
    public static let schema = "turn_timing.1"

    public static func url(directory: URL) -> URL { directory.appendingPathComponent(name) }

    /// What was kept, applied to the configured settings; nil when nothing
    /// (readable, of this schema) was.
    public static func load(directory: URL, config: AudioDaemonConfig) -> TurnTiming? {
        guard let d = try? Data(contentsOf: url(directory: directory)),
              let o = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
              o["schema"] as? String == schema, let learned = o["learned"] as? [String: Any] else { return nil }
        var t = TurnTiming(config: config)
        t.restore(learned: learned)
        return t
    }

    /// False when it could not be written (the timing is then this process's only).
    @discardableResult
    public static func save(_ timing: TurnTiming, directory: URL) -> Bool {
        let learned = timing.learned
        guard !learned.isEmpty else { return true }
        let rec: [String: Any] = ["schema": schema, "at": ISO8601DateFormatter().string(from: Date()), "learned": learned]
        guard let d = try? JSONSerialization.data(withJSONObject: rec, options: [.sortedKeys]) else { return false }
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try d.write(to: url(directory: directory), options: .atomic)
            return true
        } catch { return false }
    }
}
