//  Double-talk: is an onset during Daniel's playback the user or his echo?
//  Pure tests on synthetic signals with known ground truth (DoubleTalk.swift).

import Foundation
import Testing
@testable import JARVISAudio

/// Deterministic signals: SplitMix64 noise, one-pole low-pass, a syllabic
/// envelope — speech-like in spectrum and modulation, reproducible.
struct Synth {
    var state: UInt64
    init(seed: UInt64) { state = seed }

    mutating func uniform() -> Float {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        z ^= z >> 31
        return Float(Double(z >> 11) / Double(1 << 53)) * 2 - 1
    }

    /// Low-passed noise under a 4 Hz syllable envelope (Daniel-like).
    mutating func speech(_ n: Int, rate: Double = 16_000, amplitude: Float = 0.1) -> [Float] {
        var y: Float = 0
        return (0..<n).map { i in
            y = 0.8 * y + 0.2 * uniform()
            let env = 0.55 + 0.45 * sin(2 * .pi * 4 * Double(i) / rate)
            return amplitude * 3 * y * Float(env)
        }
    }
}

/// A voiced user: 140 Hz harmonics under a syllable envelope, from `start`.
func voiced(_ n: Int, start: Int, amplitude: Float, rate: Double = 16_000) -> [Float] {
    (0..<n).map { i in
        guard i >= start else { return 0 }
        let t = Double(i - start) / rate
        var v = 0.0
        for h in 1...5 { v += sin(2 * .pi * 140 * Double(h) * t + Double(h)) / Double(h) }
        return amplitude * Float((0.55 + 0.45 * sin(2 * .pi * 4 * t)) * v / 2.3)
    }
}

/// The room's echo path: a 12 ms and a 40 ms reflection.
func echoPath(_ r: [Float], gain: Float) -> [Float] {
    (0..<r.count).map { i in
        let a: Float = i >= 192 ? r[i - 192] : 0
        let b: Float = i >= 640 ? r[i - 640] : 0
        return gain * (a + 0.3 * b)
    }
}

func add(_ a: [Float], _ b: [Float]) -> [Float] { zip(a, b).map { $0 + $1 } }

extension OneAtATime {
@Suite struct DoubleTalkTests {
    static let rate = 16_000.0
    static let env: [String: String] = ["HOME": "/tmp"]

    var cfg: AudioDaemonConfig { AudioDaemonConfig.load(environment: Self.env) }
    var n: Int { DoubleTalkDetector.window(config: cfg, rate: Self.rate).samples }

    func estimate(_ x: [Float], _ r: [Float], _ c: AudioDaemonConfig? = nil) -> EchoContamination {
        EchoContaminationEstimator.estimate(raw: x, reference: r, sampleRate: Self.rate,
                                            maxDelayMs: (c ?? cfg).echoMaxDelayMs, overlapMs: 1000)
    }

    /// One window as the canceller leaves it: a residual of Daniel's echo that
    /// is partly linear (coherent with r) and partly not (the canceller's
    /// non-linear residue, which follows his envelope), plus the raw tap
    /// (the bare echo path). `user` is added to both taps.
    func window(seed: UInt64, echoGain: Float = 0.05, user: [Float]? = nil, c: AudioDaemonConfig? = nil)
        -> (DoubleTalkDetector.Window, reference: [Float]) {
        var g = Synth(seed: seed)
        let r = g.speech(n)
        let linear = echoPath(r, gain: echoGain)
        let residue = g.speech(n, amplitude: 0.1 * echoGain * 2.2)        // independent of r
        var processed = add(linear, residue)
        var raw = add(echoPath(r, gain: 0.5), g.speech(n, amplitude: 0.002))
        if let u = user { processed = add(processed, u); raw = add(raw, u.map { $0 * 0.3 }) }
        let k = c ?? cfg
        let edge = DoubleTalkDetector.edgeLevels(processed: processed, reference: r,
                                                 micro: Int(k.edgeWindowMs / 1000 * Self.rate),
                                                 lead: Int(k.echoMaxDelayMs / 1000 * Self.rate), minFill: k.aecMinFill)
        return (.init(processed: estimate(processed, r, c), raw: estimate(raw, r, c), fill: 1, edge: edge), r)
    }

    func learned(_ policy: DoubleTalkPolicy? = nil, windows: Int = 16, echoGain: Float = 0.05) -> DoubleTalkDetector {
        var d = DoubleTalkDetector(policy: policy ?? DoubleTalkPolicy(config: cfg), seed: nil)
        for s in 0..<windows { let ok = d.observe(echoOnly: window(seed: 1000 + UInt64(s), echoGain: echoGain).0); #expect(ok) }
        return d
    }

    @Test func theEchoOnlyResidualIsAtTheRealCancellersLevel() {
        // Strongly coherent with the reference, yet far from 1 and far above
        // the no-echo cut-off: the regime the operator's Mac measured (0.16–0.47).
        let f = window(seed: 7).0.processed.coherentFraction
        #expect(f > cfg.aecReadyResidual && f < 0.7, "f = \(f)")
    }

    @Test func anEchoOnlyOnsetIsIgnored() {
        let d = learned()
        #expect(d.mode == .doubletalk && d.armed && d.basis == "learned")
        // Never the user; an excursion of the estimator's own noise on ONE tap
        // (k deviations is a tail, not a wall) goes to the speaker match.
        let rs = (0..<12).map { d.decide(onset: window(seed: 50 + UInt64($0)).0) }
        #expect(!rs.contains { $0.verdict == .user }, "\(rs)")
        let echo = rs.filter { $0.verdict == .echo }
        #expect(echo.count >= 10 && echo.allSatisfy { $0.reason == "residual_within_echo_path" })
        #expect(rs.allSatisfy { $0.verdict == .echo || $0.reason == "residual_without_coherence_drop" })
    }

    @Test func echoPlusAnIndependentVoiceIsABargeIn() {
        let d = learned()
        // The user starts 60 % into the window (the VAD fires ~0.3–0.5 s in).
        let u = voiced(n, start: n * 6 / 10, amplitude: 0.05)
        for s in 0..<4 {
            let r = d.decide(onset: window(seed: 80 + UInt64(s), user: u).0)
            #expect(r.verdict == .user, "\(r)")
            #expect(r.reason == "residual_and_coherence" || r.reason == "residual_both_taps")
            #expect((r.residualDb ?? -.infinity) > (r.residualAbove ?? .infinity))
        }
    }

    @Test func aUserInDanielsOwnBandIsFoundOnTheUnexplainedResidual() {
        // Double-talk where both occupy the same band: the user is the same
        // kind of low-passed noise as Daniel, independent of him.
        let d = learned()
        var g = Synth(seed: 4242)
        let same = g.speech(n, amplitude: 0.03).enumerated().map { $0.offset >= n / 2 ? $0.element : 0 }
        let r = d.decide(onset: window(seed: 90, user: same).0)
        #expect(r.verdict == .user, "\(r)")
    }

    @Test func coldStartIsUnknownAndSaysSo() {
        var d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg), seed: nil)
        #expect(d.mode == .cold && !d.armed && d.basis == "none" && d.userBelow == nil)
        let r = d.decide(onset: window(seed: 1).0)
        #expect(r.verdict == .unknown && r.reason == "no_distribution")
        #expect(d.decide(onset: nil).reason == "unmeasurable")
        for s in 0..<(cfg.aecMinWindows - 1) { d.observe(echoOnly: window(seed: 300 + UInt64(s)).0) }
        #expect(d.mode == .cold)                                  // one window short
        d.observe(echoOnly: window(seed: 399).0)
        #expect(d.mode != .cold && d.basis == "learned")
    }

    @Test func theSeedComesFromConfigurationForThisDeviceAndWindowOnly() {
        var e = Self.env
        e["JARVIS_AUDIOD_AEC_SEED_MEAN"] = "0.261"
        e["JARVIS_AUDIOD_AEC_SEED_DEVIATION"] = "0.069"
        e["JARVIS_AUDIOD_AEC_SEED_WINDOWS"] = "8"
        e["JARVIS_AUDIOD_AEC_SEED_WINDOW_MS"] = "2048"            // probe-echo's 32768 samples at 16 kHz
        e["JARVIS_AUDIOD_AEC_SEED_DEVICE"] = "MacBook Pro Microphone"
        let c = AudioDaemonConfig.load(environment: e)
        #expect(c.rejected.isEmpty)
        // The window is derived from the seed's: 7 blocks of 8192 at 120 ms.
        let w = DoubleTalkDetector.window(config: c, rate: Self.rate)
        #expect(w.samples == 32_768 && w.basis == "seed")
        let s = DoubleTalkDetector.Seed.from(config: c, device: "MacBook Pro Microphone", rate: Self.rate)
        #expect(s.seed == .init(mean: 0.261, deviation: 0.069, windows: 8, device: "MacBook Pro Microphone"))
        let d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: c), seed: s.seed)
        #expect(d.basis == "seeded" && abs((d.userBelow ?? 0) - (0.261 - c.doubleTalkK * 0.069)) < 1e-12)
        // The operator's ledger includes the canceller converging (0.47 → 0.16):
        // at the default margin it cannot separate on its own, and says so —
        // live windows narrow it. A tighter margin separates at once.
        #expect(d.mode == .inseparable && !d.armed)
        var p2 = DoubleTalkPolicy(config: c); p2.k = 2
        let d2 = DoubleTalkDetector(policy: p2, seed: s.seed)
        #expect(d2.mode == .doubletalk && d2.armed)
        // Another input: not applied, and why.
        let other = DoubleTalkDetector.Seed.from(config: c, device: "AirPods", rate: Self.rate)
        #expect(other.seed == nil && other.why.contains("AirPods"))
        // The operator's own window that is not the seed's: a different statistic.
        e["JARVIS_AUDIOD_DOUBLETALK_BLOCKS"] = "3"
        let mismatch = DoubleTalkDetector.Seed.from(config: AudioDaemonConfig.load(environment: e),
                                                    device: "MacBook Pro Microphone", rate: Self.rate)
        #expect(mismatch.seed == nil && mismatch.why.contains("window"))
        // Incomplete or invalid: not applied; the invalid value is reported.
        e["JARVIS_AUDIOD_DOUBLETALK_BLOCKS"] = nil
        e["JARVIS_AUDIOD_AEC_SEED_MEAN"] = "1.5"
        let bad = AudioDaemonConfig.load(environment: e)
        #expect(bad.aecSeedMean == nil && bad.rejected.contains("JARVIS_AUDIOD_AEC_SEED_MEAN=1.5"))
        #expect(DoubleTalkDetector.Seed.from(config: bad, device: "MacBook Pro Microphone", rate: Self.rate).seed == nil)
        #expect(DoubleTalkDetector.Seed.from(config: cfg, device: "x", rate: Self.rate).why == "no calibration seed")
    }

    @Test func theDistributionIsLearnedOnlineFromTheSeed() {
        let seed = DoubleTalkDetector.Seed(mean: 0.6, deviation: 0.05, windows: 8, device: "d")
        var d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg), seed: seed)
        let live = window(seed: 5).0.processed.coherentFraction
        var last = 0.6
        for s in 0..<24 {
            d.observe(echoOnly: window(seed: 500 + UInt64(s)).0)
            let m = d.fraction.mean!
            #expect(abs(m - live) <= abs(last - live) + 0.02)    // moves toward what is measured
            last = m
        }
        #expect(abs(last - live) < 0.1 && d.basis == "learned" && d.liveWindows == 24)
        // Energies are learned live only (the ledger holds none).
        #expect(d.residualDb.observations == 24 && d.rawResidualDb.observations == 24 && d.residualAbove != nil)
        // A new seed (new device or calibration) restarts from it.
        d.update(policy: d.policy, seed: .init(mean: 0.3, deviation: 0.02, windows: 4, device: "e"))
        #expect(d.fraction.mean == 0.3 && d.liveWindows == 0 && d.residualDb.observations == 0)
        // The same seed again does not.
        d.observe(echoOnly: window(seed: 9).0)
        d.update(policy: d.policy, seed: .init(mean: 0.3, deviation: 0.02, windows: 4, device: "e"))
        #expect(d.liveWindows == 1)
    }

    @Test func seededOnlyTheCoherenceTestDecides() {
        // Before any live window there are no energies: F alone.
        let d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg),
                                   seed: .init(mean: 0.3, deviation: 0.02, windows: 8, device: "d"))
        var echoOnly = window(seed: 3).0
        echoOnly.processed.coherentFraction = 0.31
        #expect(d.decide(onset: echoOnly).verdict == .echo)
        echoOnly.processed.coherentFraction = 0.1
        let r = d.decide(onset: echoOnly)
        #expect(r.verdict == .user && r.reason == "below_echo")
    }

    @Test func aCancellerThatLeavesNothingIsConverged() {
        var d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg), seed: nil)
        let r = window(seed: 1).reference
        let silent = estimate([Float](repeating: 0, count: n), r)        // the offline room's processed tap
        for _ in 0..<cfg.aecMinWindows { d.observe(echoOnly: .init(processed: silent, raw: nil, fill: 1)) }
        #expect(d.mode == .converged && d.armed)
        #expect(d.decide(onset: .init(processed: silent, raw: nil, fill: 1)).reason == "converged")
    }

    @Test func aDistributionNothingCanFallBelowIsUnknown() {
        let d = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg),
                                   seed: .init(mean: 0.2, deviation: 0.15, windows: 8, device: "d"))
        #expect(d.mode == .inseparable && !d.armed)
        #expect(d.decide(onset: window(seed: 2).0).reason == "inseparable")
    }

    @Test func aPartlyFilledWindowNeitherTeachesNorDecides() {
        var d = learned()
        var w = window(seed: 11).0
        w.fill = cfg.aecMinFill - 0.01
        let before = d.liveWindows
        let taken = d.observe(echoOnly: w)
        #expect(!taken && d.liveWindows == before)
        let r = d.decide(onset: w)
        #expect(r.verdict == .unknown && r.reason == "partial_reference")
    }

    @Test func noReferenceInTheWindowCannotBeEcho() {
        let d = learned()
        let r = d.decide(onset: .init(processed: .none(), raw: nil, fill: 0))
        #expect(r.verdict == .user && r.reason == "no_reference")
    }

    @Test func aVolumeStepIsNotABargeInAndIsReLearned() {
        var d = learned()
        // Daniel 6 dB louder (volume up): the residual rises with him but stays
        // coherent with him — never "the user".
        let r = d.decide(onset: window(seed: 700, echoGain: 0.1).0)
        #expect(r.verdict != .user, "\(r)")
        // The echo path is re-learned: after decaying in, the same echo is echo.
        for s in 0..<24 { d.observe(echoOnly: window(seed: 800 + UInt64(s), echoGain: 0.1).0) }
        #expect(d.decide(onset: window(seed: 900, echoGain: 0.1).0).verdict == .echo)
    }

    @Test func thresholdsAreConfigurationNotConstants() {
        // The same onset: k decides how far below/above is "significant".
        let u = voiced(n, start: n * 9 / 10, amplitude: 0.008)          // a faint, late onset
        let w = window(seed: 81, user: u).0
        func policy(k: Double) -> DoubleTalkPolicy {
            var p = DoubleTalkPolicy(config: cfg); p.k = k; return p
        }
        let loose = learned(policy(k: 0.01)).decide(onset: w)
        let strict = learned(policy(k: 50)).decide(onset: w)
        #expect(loose.verdict != strict.verdict, "\(loose) vs \(strict)")
        #expect(strict.verdict != .user)
        // The windows needed and the fill required are configuration too.
        var e = Self.env
        e["JARVIS_AUDIOD_AEC_MIN_WINDOWS"] = "5"
        e["JARVIS_AUDIOD_AEC_MIN_FILL"] = "0.5"
        e["JARVIS_AUDIOD_DOUBLETALK_K"] = "3"
        let c = AudioDaemonConfig.load(environment: e)
        let p = DoubleTalkPolicy(config: c)
        #expect(p.minWindows == 5 && p.minFill == 0.5 && p.k == 3 && p.noEchoAt == c.aecReadyResidual)
        var d = DoubleTalkDetector(policy: p, seed: nil)
        var half = window(seed: 12).0
        half.fill = 0.6
        let accepted = d.observe(echoOnly: half)
        #expect(accepted)                                            // accepted at a 0.5 fill
        for s in 0..<3 { d.observe(echoOnly: window(seed: 20 + UInt64(s)).0) }
        #expect(d.mode == .cold)                                     // 4 < 5 windows
        d.observe(echoOnly: window(seed: 30).0)
        #expect(d.mode != .cold)
    }

    @Test func configDefaultsAndRejections() {
        let d = cfg
        #expect(d.aecMinWindows == 4 && d.aecMinFill == 0.8 && d.doubleTalkK == 4 && d.doubleTalkBlocks == nil)
        #expect(d.aecSeedMean == nil && d.aecSeedDevice == nil && d.bargeInVerdictCapMs == 2000)
        #expect(DoubleTalkDetector.window(config: d, rate: Self.rate).basis == "default")
        let bad = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_AEC_MIN_WINDOWS": "0",
                                                       "JARVIS_AUDIOD_AEC_MIN_FILL": "1.5",
                                                       "JARVIS_AUDIOD_DOUBLETALK_K": "-1",
                                                       "JARVIS_AUDIOD_DOUBLETALK_BLOCKS": "1",
                                                       "JARVIS_AUDIOD_AEC_SEED_WINDOWS": "x"])
        #expect(bad.rejected.count == 5 && bad.aecMinWindows == 4 && bad.doubleTalkBlocks == nil)
        #expect(DoubleTalkDetector.blocks(windowMs: 2048, maxDelayMs: 120, rate: Self.rate) == 7)
        #expect(DoubleTalkDetector.blocks(windowMs: 1000, maxDelayMs: 120, rate: Self.rate) == nil)
    }

    @Test func theEchoLevelIsNotMovedByWindowsThatAreNotIt() {
        // The normal distribution's own constant, solved rather than typed in.
        #expect(abs(EchoLevel.normalQuartile - 0.6744898) < 1e-6)
        func bar(_ e: EchoLevel) -> Double { e.level(k: 4, minimum: 4)!.above }
        // On a normal sample it reads the centre and the mean absolute
        // deviation a mean + deviation would (k keeps its meaning).
        var g = Synth(seed: 99)
        var normal = EchoLevel()
        let xs = (0..<EchoLevel.memory).map { _ in -20 + 3 * Double((0..<12).reduce(Float(0)) { a, _ in a + g.uniform() }) / 2 }
        xs.forEach { normal.observe($0) }
        let mean = xs.reduce(0, +) / Double(xs.count)
        let mad = xs.reduce(0) { $0 + abs($1 - mean) } / Double(xs.count)
        let n = normal.level(k: 4, minimum: 4)!
        #expect(abs(n.center - mean) < mad && n.deviation > mad / 2 && n.deviation < mad * 2,
                "center \(n.center) vs \(mean); deviation \(n.deviation) vs \(mad)")

        var t = EchoLevel()
        for x in [-14.0, -15, -13, -16, -14.5, -15.5] { t.observe(x) }
        let clean = bar(t)
        #expect(clean > -13 && clean < -8 && t.observations == 6, "\(clean)")
        // What the operator's Mac did (2026-11-09): windows tens of dB DOWN
        // (the canceller's suppressor gating) between the ordinary ones — a
        // few, or as many as the ordinary ones. They are another level, not
        // spread of this one: the bar stays where it was...
        for gatedWindows in [2, 5, 9] {
            var gated = t
            for i in 0..<gatedWindows { gated.observe(-85 + Double(i % 3)) }
            #expect(abs(bar(gated) - clean) < 2.5, "\(gatedWindows) gated: \(bar(gated)) vs \(clean)")
        }
        // ...where a mean and a symmetric deviation put it above any voice.
        var jk = JacobsonKarels(warmup: 4)
        for x in [-14.0, -15, -13, -16, -14.5, -15.5, -85, -85, -85, -85, -85] { jk.observe(x) }
        #expect(jk.mean! + 4 * jk.deviation > 60)
        // Windows that held something louder (a missed talk-over, a window
        // normalised by next to no reference) among the echo: the bar stays
        // with the echo, far under them.
        var missed = t
        missed.observe(5); missed.observe(30)
        #expect(bar(missed) < -5, "\(bar(missed))")
        // A louder level that HOLDS (the canceller now leaks more, learned
        // window after window) becomes the level once it has the windows a
        // distribution needs.
        var leak = t
        for x in [-14.2, -15.2, -13.6, -15.8, -14.4, -15.1] { leak.observe(x) }
        for x in [-4.0, -5, -3.5] { leak.observe(x) }
        #expect(bar(leak) < -5)                                          // three: not yet a level
        leak.observe(-4.5)
        #expect(leak.level(k: 4, minimum: 4)!.center > -6 && bar(leak) < 3, "\(leak.level(k: 4, minimum: 4)!)")
        // It remembers a bounded number of windows, derived from the RFC's gain.
        #expect(EchoLevel.memory == 15)
        let seen = leak.observations
        for i in 0..<40 { leak.observe(Double(i)) }
        #expect(leak.recent.count == EchoLevel.memory && leak.observations == seen + 40 && leak.recent.first == 25)
        var none = EchoLevel()
        #expect(none.level(k: 4, minimum: 4) == nil)
        none.observe(.nan); none.observe(-3)
        let one = none.level(k: 4, minimum: 4)!
        #expect(none.observations == 1 && one.center == -3 && one.deviation == 0 && one.above == -3)
    }

    @Test func aCancellerThatGatesBetweenLeaksDoesNotHideTheUser() {
        // The measured failure: echo-only windows in which the processed tap
        // is all but silent raised the bar past +100 dB, and every talk-over
        // was "echo". They leave the bar where it was; the user is found.
        var d = learned()
        let before = try! #require(d.residualAbove)
        for s in 0..<6 { let ok = d.observe(echoOnly: window(seed: 2000 + UInt64(s), echoGain: 0.00005).0); #expect(ok) }
        let after = try! #require(d.residualAbove)
        #expect(after <= before + 1, "bar \(before) -> \(after)")
        let u = voiced(n, start: n * 6 / 10, amplitude: 0.05)
        for s in 0..<4 {
            let r = d.decide(onset: window(seed: 80 + UInt64(s), user: u).0)
            #expect(r.verdict == .user, "\(r)")
        }
        // What withholds a window: power the echo path does not predict.
        func decision(_ v: DoubleTalkVerdict, _ reason: String) -> DoubleTalkDecision {
            DoubleTalkDecision(verdict: v, reason: reason, fraction: nil, fill: 1, mean: nil, deviation: nil,
                               userBelow: nil, basis: "learned")
        }
        #expect(decision(.user, "residual_both_taps").showsAnotherSource)
        #expect(decision(.unknown, DoubleTalkDecision.unattributedRise).showsAnotherSource)
        #expect(!decision(.unknown, "no_distribution").showsAnotherSource)
        #expect(!decision(.unknown, "partial_reference").showsAnotherSource)
        #expect(!decision(.echo, "residual_within_echo_path").showsAnotherSource)
    }

    @Test func theEdgeFindsAVoiceTheLongWindowAveragesAway() {
        let d = learned()
        #expect(d.edgeAbove != nil && d.edgeDb.observations == 16)
        // Daniel alone: his loudest instants are what the level was learned on.
        let alone = (0..<12).map { d.decide(onset: window(seed: 50 + UInt64($0)).0) }
        #expect(alone.allSatisfy { !$0.edge && $0.edgeDb != nil }, "\(alone.filter { $0.edge })")
        // A voice that has JUST started — the last 150 ms of the window: the
        // long window still reads echo (its power is averaged with all Daniel
        // said before it), the last micro-window does not.
        var found = 0
        for s in 0..<6 {
            let u = voiced(n, start: n - 2400, amplitude: 0.05)
            let r = d.decide(onset: window(seed: 600 + UInt64(s), user: u).0)
            #expect(r.verdict != .user, "\(r)")                        // not yet decidable the slow way
            if r.edge { found += 1; #expect(r.showsAnotherSource && (r.edgeDb ?? -.infinity) > (r.edgeAbove ?? .infinity)) }
        }
        #expect(found == 6)
        // Not before the level is learned: a cold detector has no edge to compare with.
        let cold = DoubleTalkDetector(policy: DoubleTalkPolicy(config: cfg), seed: nil)
        #expect(!cold.decide(onset: window(seed: 601, user: voiced(n, start: n - 2400, amplitude: 0.05)).0).edge)
    }

    @Test func microWindowsAreLevelsAgainstWhatDanielCouldStillBeSaying() {
        let micro = 3200, lead = 1920
        var g = Synth(seed: 5)
        let r = g.speech(16_000)
        let echo = echoPath(r, gain: 0.05)
        let quiet = DoubleTalkDetector.edgeLevels(processed: echo, reference: r, micro: micro, lead: lead, minFill: 0.8)
        #expect(quiet.last != nil && quiet.peak != nil && quiet.peak! >= quiet.last! && !quiet.lastUnreferenced)
        // A voice in the last micro-window only: the last level rises, by about its power.
        let loud = DoubleTalkDetector.edgeLevels(processed: add(echo, voiced(16_000, start: 16_000 - 1600, amplitude: 0.1)),
                                                 reference: r, micro: micro, lead: lead, minFill: 0.8)
        #expect(loud.last! > quiet.peak! + 6 && loud.peak == loud.last)
        // Daniel silent for the last micro-window and the echo path before it:
        // what is heard there cannot be his echo.
        var paused = r
        for i in (16_000 - micro - lead)..<16_000 { paused[i] = 0 }
        let gone = DoubleTalkDetector.edgeLevels(processed: voiced(16_000, start: 14_000, amplitude: 0.05),
                                                 reference: paused, micro: micro, lead: lead, minFill: 0.8)
        #expect(gone.lastUnreferenced && gone.last == nil)
        // The first instants of a sentence (most of the span silent): not a
        // level comparable with the learned ones — neither an edge nor "no reference".
        var starting = [Float](repeating: 0, count: 16_000)
        for i in (16_000 - 1200)..<16_000 { starting[i] = r[i] }
        let start = DoubleTalkDetector.edgeLevels(processed: echoPath(starting, gain: 0.05), reference: starting,
                                                  micro: micro, lead: lead, minFill: 0.8)
        #expect(start.last == nil && !start.lastUnreferenced)
        // Too short for one micro-window: nothing.
        #expect(DoubleTalkDetector.edgeLevels(processed: [0.1], reference: [0.1], micro: micro, lead: lead, minFill: 0.8).peak == nil)
        let c = cfg
        #expect(c.edgePauseEnabled && c.edgeWindowMs == 200)
        let off = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_EDGE_PAUSE_ENABLED": "false",
                                                       "JARVIS_AUDIOD_EDGE_WINDOW_MS": "-5"])
        #expect(!off.edgePauseEnabled && off.edgeWindowMs == 200 && off.rejected == ["JARVIS_AUDIOD_EDGE_WINDOW_MS=-5"])
    }

    @Test func jacobsonKarelsIsRFC6298() {
        var e = JacobsonKarels()
        e.observe(0.4)
        #expect(e.mean == 0.4 && e.deviation == 0.2 && e.observations == 1)
        e.observe(0.2)
        #expect(abs(e.deviation - (0.75 * 0.2 + 0.25 * 0.2)) < 1e-12)
        #expect(abs(e.mean! - (0.875 * 0.4 + 0.125 * 0.2)) < 1e-12)
        e.observe(.nan)
        #expect(e.observations == 2)
        // A warm-up measures the spread instead of assuming half the first sample.
        var w = JacobsonKarels(warmup: 2)
        w.observe(-24); w.observe(-22)
        #expect(w.mean == -23 && w.deviation == 1 && w.observations == 2)
        w.observe(-23)
        #expect(abs(w.deviation - 0.75) < 1e-12 && w.mean == -23)
        // The pre-roll uses the same estimator.
        var p = PreRollEstimator(geometry: VADGeometry(windowSamples: 4096, hopSamples: 4096, sampleRate: 16_000,
                                                        onsetWindows: 1), floorMs: 0, ceilingMs: 3000)
        p.observe(delay: 0.4); p.observe(delay: 0.2)
        #expect(p.srtt == e.mean && p.rttvar == e.deviation && p.observations == 2)
    }
}
}
