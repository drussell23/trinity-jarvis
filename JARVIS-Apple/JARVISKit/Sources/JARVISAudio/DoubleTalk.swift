//  DoubleTalk.swift
//  JARVISAudio
//
//  Is a VAD onset during Daniel's playback the user, or Daniel's own echo?
//
//  WHY NOT A GLOBAL "CONVERGED" LATCH
//  ----------------------------------
//  The canceller (VPIO) never removes Daniel completely: on the operator's
//  Mac `probe-echo` measured the PROCESSED tap's echo-explained fraction at
//  0.47 → 0.16 while he spoke alone, settling around 0.2. A latch that holds
//  every onset until that residual falls to the RAW tap's no-echo cut-off
//  (0.16, a different quantity: the estimator's floor with Daniel SILENT)
//  is almost never released, so the user could not talk over him.
//
//  THE DECISION, PER ONSET
//  -----------------------
//  The daemon rendered Daniel, so it holds his exact reference r for the
//  window that ends at the onset's trigger. On each tap x of that window
//  (processed always, raw when mapped by host time) the coherence estimator
//  (`EchoContaminationEstimator`) splits x's power into what r linearly
//  explains (fraction f, per frequency bin) and what it does not.
//
//  While the user is silent the daemon LEARNS the echo path on live playback,
//  window by window: per tap the echo-only unexplained-to-reference energy
//  U = 10·log10((1 − f)·Ex/Er) dB, the path gain Ex/Er, and the processed
//  tap's f (seeded from the calibration ledger's `processed_residual` for
//  this input device). The fraction and the gains are a mean + deviation
//  (`JacobsonKarels`, RFC 6298 gains); U, which is only ever tested from
//  ABOVE, is read robustly from its recent windows (`EchoLevel`).
//  All follow a volume, room or canceller change within the same memory
//  (~2/α windows); a graph rebuild (new device, wake) starts a new detector.
//
//  WHY U IS NOT A MEAN + DEVIATION
//  -------------------------------
//  U is a logarithm with no lower bound: a window in which the canceller's
//  suppressor gates the processed tap reads tens of dB under one in which it
//  leaks. A symmetric deviation counts that fall as spread, so mean + k·dev
//  — the bar an onset must EXCEED — rose with every quiet window: measured on
//  the operator's Mac (2026-11-09) the processed bar went −2 → +150 dB in
//  twenty seconds, above anything a voice can reach, and every talk-over was
//  "echo". The level is therefore read robustly (`EchoLevel`): the median of
//  the recent windows and the median distance between pairs of them, which a
//  minority of windows — gated, mis-measured, or holding a missed user — do
//  not move; and when the windows hold two levels k deviations apart, the
//  bar belongs to the upper one, not to a centre between them.
//
//  WHAT TEACHES IT
//  ---------------
//  Only windows that are echo and nothing else. A window in which an onset
//  showed power the echo path does not predict (`showsAnotherSource`: the
//  user, or a rise on one tap) is NOT learned — the ears withhold it — unless
//  the speaker match then says that speech was not the owner's. An onset
//  that could not be decided for want of knowledge (no distribution yet, a
//  partly filled window) is evidence of nothing and withholds nothing, so
//  the distribution can always form. Windows that held the user and were
//  learned as echo raised the bar under the user's voice, and each miss made
//  the next more likely.
//
//  At an onset during playback:
//    E  the onset window's U exceeds the learned echo-only U by more than
//       k deviations — power the echo path does not predict from r. It is the
//       per-bin INCOHERENT residual, so the user is found even in the bands
//       Daniel occupies; raw energy never decides.
//    F  the processed tap's f fell below the echo-only mean − k·deviation —
//       the coherence with Daniel broke.
//  No E (on any learned tap) → Daniel's echo: ignored, counted, reported.
//  E with F, or E on both taps → the user: Daniel stops at once.
//  E alone on one tap → unknown (a volume step raises U without breaking
//  coherence): the speaker match decides. Before energies are learned (the
//  ledger holds none: seeded, first windows) F alone decides.
//
//  Two states are decided without the per-onset test:
//    * converged — mean + k·deviation ≤ the microphone's no-echo cut-off
//      (`aecReadyResidual`): the canceller leaves no measurable Daniel, so an
//      onset cannot be his echo. (The offline room's perfect canceller.)
//    * no distribution yet (cold start: no calibration and too few live
//      windows), or one that cannot separate (mean − k·deviation ≤ 0: no
//      fraction could fall below it): the decision is UNKNOWN. Daniel is not
//      stopped on it; the onset goes to the backend's speaker match, and only
//      a verified owner stops him (`barge_in_verdict`) — the most
//      conservative behaviour that still lets the owner interrupt.
//
//  Both the online measurement and the onset use the SAME window length
//  (`measurementWindow`), so the onset's f and the distribution are the same
//  statistic.
//
//  THE EDGE (why a second, short window)
//  -------------------------------------
//  The measurement window must be long: coherence needs several blocks, each
//  several echo paths long. But a voice that has just started fills only its
//  last instants, so its power is averaged with everything Daniel said
//  before it — the first decisions on a talk-over read as echo until the
//  user has spoken for most of a window. Coherence cannot be measured on a
//  short window; LEVEL can. So each window is also cut into micro-windows
//  (`edgeWindowMs`), and for each the processed tap's level is taken against
//  Daniel's reference level over the same span plus the longest echo path
//  before it (what could still be arriving). Echo-only, the loudest
//  micro-window of each learned window teaches a level (`EchoLevel`); at an
//  onset the LAST micro-window is the edge when it is louder than that level
//  by k deviations — or when Daniel had nothing in it at all. A micro-window
//  Daniel only partly fills (the first instants of a sentence) is neither
//  learned nor an edge: the slower evidence decides there, as before.
//
//  An edge is fast evidence, not proof: it PAUSES Daniel (reversible; his
//  timeline is kept) instead of stopping him. With him silent, what is still
//  heard once his echo has died is not him: speech that goes on is held for
//  the speaker match (owner: he stops, and it becomes the turn; clearly
//  someone else: he resumes); silence means the edge was his own, and he
//  resumes. Nothing an edge does is learned as echo.

import Foundation

/// Jacobson/Karels smoothed mean and mean deviation — the estimator TCP uses
/// for its retransmit timer (RFC 6298 §2) and the repo uses for every value
/// that must track a path (`link_transport.RttEstimator`, the pre-roll). The
/// gains are the RFC's, not tunables of this file.
public struct JacobsonKarels: Sendable, Equatable {
    /// RFC 6298 α (mean gain) and β (deviation gain).
    public static let alpha = 1.0 / 8
    public static let beta = 1.0 / 4

    public private(set) var mean: Double?
    public private(set) var deviation: Double = 0
    public private(set) var observations = 0
    /// Observations summarised as a batch (mean, mean absolute deviation)
    /// before the recursive gains take over; 0 is RFC 6298's own start.
    public let warmup: Int
    private var batch: [Double] = []

    /// RFC 6298 initialises the deviation to half the first sample — right
    /// for a round-trip time, meaningless for a quantity in dB or near 1. A
    /// `warmup` of n starts instead from the first n observations' own mean
    /// and mean absolute deviation (the same statistics a calibration seed
    /// carries), so the spread is measured, not assumed.
    public init(warmup: Int = 0) { self.warmup = max(0, warmup) }

    /// A prior measured elsewhere: mean, mean absolute deviation, and how many
    /// observations it summarises.
    public init(mean: Double, deviation: Double, observations: Int) {
        warmup = 0
        self.mean = mean
        self.deviation = max(0, deviation)
        self.observations = max(0, observations)
    }

    public mutating func observe(_ x: Double) {
        guard x.isFinite else { return }
        observations += 1
        if observations <= warmup {
            batch.append(x)
            let m = batch.reduce(0, +) / Double(batch.count)
            mean = m
            deviation = batch.reduce(0) { $0 + abs($1 - m) } / Double(batch.count)
            if observations == warmup { batch = [] }
            return
        }
        guard let m = mean else {
            // RFC 6298 (2.2): the first sample sets the mean, its half the deviation.
            mean = x; deviation = abs(x) / 2; return
        }
        deviation = (1 - Self.beta) * deviation + Self.beta * abs(m - x)
        mean = (1 - Self.alpha) * m + Self.alpha * x
    }
}

/// The level of an echo-only quantity that is only ever tested from ABOVE,
/// from its most recent windows: a centre and a deviation that a window
/// which is not echo, or not representative, does not move.
///
///   * Centre and deviation are the median and the median distance between
///     pairs of windows (expressed as the mean absolute deviation of a normal
///     distribution with that pairwise median, so `k` means here what it
///     means for every other statistic of the detector). Fewer than about a
///     quarter of the windows being something else — on either side, however
///     far — do not move them.
///   * When the windows hold TWO levels (a suppressor that gates, then
///     leaks), told apart by the detector's own `k` deviations, the bar
///     belongs to the upper one once it holds the windows a distribution
///     needs: the lower level is not spread of the upper.
public struct EchoLevel: Sendable, Equatable {
    /// Windows remembered: the boxcar with the same mean age as the
    /// Jacobson/Karels mean every other statistic here uses (2/α − 1), so the
    /// energies follow a change of volume, room or canceller as fast as the
    /// fraction does. Derived from the RFC's gain, not a tunable of this file.
    public static let memory = max(2, Int((2 / JacobsonKarels.alpha - 1).rounded()))

    /// Properties of the standard normal distribution (not tunables): its
    /// third quartile, solved once; the ratio of its mean absolute deviation
    /// to the median distance between two draws (√2 · that quartile · σ).
    static let normalQuartile: Double = {
        var lo = 0.0, hi = 4.0
        while hi - lo > 1e-12 {
            let mid = (lo + hi) / 2
            if 0.5 * erfc(-mid / 2.0.squareRoot()) < 0.75 { lo = mid } else { hi = mid }
        }
        return (lo + hi) / 2
    }()
    static let deviationPerPairwiseMedian = (2 / Double.pi).squareRoot() / (2.0.squareRoot() * normalQuartile)

    public private(set) var recent: [Double] = []
    /// Windows observed since the start (not only those remembered).
    public private(set) var observations = 0

    public init() {}

    public mutating func observe(_ x: Double) {
        guard x.isFinite else { return }
        observations += 1
        recent.append(x)
        if recent.count > Self.memory { recent.removeFirst(recent.count - Self.memory) }
    }

    static func median(_ sorted: [Double]) -> Double? {
        guard !sorted.isEmpty else { return nil }
        let m = sorted.count / 2
        return sorted.count % 2 == 1 ? sorted[m] : (sorted[m - 1] + sorted[m]) / 2
    }

    /// The deviation of `sorted`: the median distance between its pairs, as a
    /// normal distribution's mean absolute deviation (0 for one value).
    static func deviation(_ sorted: [Double]) -> Double {
        var d: [Double] = []
        d.reserveCapacity(sorted.count * (sorted.count - 1) / 2)
        for i in sorted.indices { for j in sorted.indices where j > i { d.append(sorted[j] - sorted[i]) } }
        return (median(d.sorted()) ?? 0) * deviationPerPairwiseMedian
    }

    /// The windows the level is read from, ascending: all of them, or — when
    /// they split (Otsu: the cut that maximises the between-class variance)
    /// into two levels more than `k` of their own deviations apart, and the
    /// upper one holds at least `minimum` windows — the upper level alone.
    public func basis(k: Double, minimum: Int) -> [Double] {
        let s = recent.sorted()
        guard s.count >= 2 else { return s }
        let total = s.reduce(0, +)
        var best = (cut: 0, variance: -Double.infinity)
        var low = 0.0
        for cut in 1..<s.count {
            low += s[cut - 1]
            let a = Double(cut), b = Double(s.count - cut)
            let gap = low / a - (total - low) / b
            let v = a * b * gap * gap
            if v > best.variance { best = (cut, v) }
        }
        let lower = Array(s[..<best.cut]), upper = Array(s[best.cut...])
        guard upper.count >= max(1, minimum), let lo = Self.median(lower), let hi = Self.median(upper) else { return s }
        let within = (Double(lower.count) * Self.deviation(lower) + Double(upper.count) * Self.deviation(upper))
            / Double(s.count)
        return hi - lo > k * within && hi > lo ? upper : s
    }

    /// The centre and deviation of the level, and the bar `k` deviations
    /// above it; nil before any window.
    public func level(k: Double, minimum: Int) -> (center: Double, deviation: Double, above: Double)? {
        let b = basis(k: k, minimum: minimum)
        guard let c = Self.median(b) else { return nil }
        let d = Self.deviation(b)
        return (c, d, c + k * d)
    }
}

public enum DoubleTalkVerdict: String, Sendable, Codable {
    /// The onset is the user (barge-in).
    case user
    /// Daniel's echo explains it: ignored.
    case echo
    /// Cannot be told from the signal: the speaker match decides.
    case unknown
}

/// One onset's decision, as reported (`doubletalk` frame, `speech_start`).
public struct DoubleTalkDecision: Sendable, Equatable, Codable {
    public var verdict: DoubleTalkVerdict
    /// user: `converged` | `no_reference` | `below_echo` | `residual_and_coherence`
    /// | `residual_both_taps`; echo: `echo_explained` | `residual_within_echo_path`;
    /// unknown: `no_distribution` | `inseparable` | `partial_reference` |
    /// `residual_without_coherence_drop` | `unmeasurable`
    public var reason: String
    /// What the daemon does: `stop` (Daniel stopped now), `listen` (barge-in
    /// disabled: the turn is heard, Daniel goes on), `verify` (the speaker
    /// match decides), `hold` (unknown and no speaker match available: held
    /// like an echo), `ignore` (echo). Set by the ears.
    public var action: String = ""
    /// Echo-explained fraction of the onset window (processed tap); nil when unmeasured.
    public var fraction: Double?
    /// Share of the window Daniel was audible.
    public var fill: Double
    /// The echo-only distribution compared against.
    public var mean: Double?
    public var deviation: Double?
    /// The fraction below which the onset is the user (mean − k·deviation).
    public var userBelow: Double?
    /// `none` | `seeded` | `learned`
    public var basis: String
    /// Unexplained-to-reference energy of the window (dB), processed and raw
    /// tap, and the levels above which each is more than the echo path predicts.
    public var residualDb: Double?
    public var residualAbove: Double?
    public var rawResidualDb: Double?
    public var rawResidualAbove: Double?
    /// The onset's last micro-window: its level against Daniel's reference
    /// (dB), the level above which it is more than any echo-only micro-window,
    /// and whether it is an edge (above it, or nothing of Daniel's in it).
    public var edgeDb: Double? = nil
    public var edgeAbove: Double? = nil
    public var edge: Bool = false
    /// The mouth's state behind the window's reference (`Mouth.referenceTrace`).
    public var reference: ReferenceTrace? = nil

    /// The onset showed power the echo path does not predict: the user, or a
    /// rise on one tap that only the speaker match can attribute. (An unknown
    /// for want of knowledge — no distribution, a partly filled window — is
    /// evidence of nothing.) The window it fell in is not learned as echo.
    public static let unattributedRise = "residual_without_coherence_drop"
    public var showsAnotherSource: Bool { verdict == .user || reason == Self.unattributedRise || edge }

    enum CodingKeys: String, CodingKey {
        case verdict, reason, action, fraction, fill, mean, deviation, basis
        case userBelow = "user_below"
        case residualDb = "residual_db", residualAbove = "residual_above_db"
        case rawResidualDb = "raw_residual_db", rawResidualAbove = "raw_residual_above_db"
        case edgeDb = "edge_db", edgeAbove = "edge_above_db", edge, reference
    }
}

/// The settings the decision uses, all from `AudioDaemonConfig`.
public struct DoubleTalkPolicy: Sendable, Equatable {
    /// Deviations below the echo-only mean an onset must fall to be the user.
    public var k: Double
    /// Live echo-only windows before an unseeded distribution is believed.
    public var minWindows: Int
    /// Share of a window Daniel must fill for it to measure the canceller.
    public var minFill: Double
    /// The microphone's no-echo cut-off: an echo-only distribution wholly at
    /// or below it means the canceller leaves no measurable Daniel.
    public var noEchoAt: Double

    public init(k: Double, minWindows: Int, minFill: Double, noEchoAt: Double) {
        self.k = k; self.minWindows = max(1, minWindows); self.minFill = minFill; self.noEchoAt = noEchoAt
    }

    public init(config c: AudioDaemonConfig) {
        self.init(k: c.doubleTalkK, minWindows: c.aecMinWindows, minFill: c.aecMinFill, noEchoAt: c.aecReadyResidual)
    }
}

/// The echo-only residual distribution of the processed tap, seeded from
/// calibration and learned on live playback, and the per-onset decision.
public struct DoubleTalkDetector: Sendable, Equatable {
    /// A calibration's echo-only distribution for one input device.
    public struct Seed: Sendable, Equatable {
        public var mean: Double
        public var deviation: Double
        public var windows: Int
        public var device: String
        public init(mean: Double, deviation: Double, windows: Int, device: String) {
            self.mean = mean; self.deviation = deviation; self.windows = windows; self.device = device
        }

        /// The seed the configuration carries for `device`, or nil with why:
        /// none sent, incomplete, measured on another input, or over a window
        /// that is not this daemon's (a different statistic).
        public static func from(config c: AudioDaemonConfig, device: String, rate: Double) -> (seed: Seed?, why: String) {
            guard let m = c.aecSeedMean, let d = c.aecSeedDeviation, let n = c.aecSeedWindows,
                  let dev = c.aecSeedDevice, let w = c.aecSeedWindowMs else {
                return (nil, c.aecSeedDevice == nil ? "no calibration seed" : "incomplete calibration seed")
            }
            guard dev == device else { return (nil, "seed measured on \(dev), input is \(device)") }
            let mine = DoubleTalkDetector.window(config: c, rate: rate)
            guard abs(w / 1000 * rate - Double(mine.samples)) < 1 else {
                return (nil, "seed window \(w) ms is not this daemon's \(Double(mine.samples) / rate * 1000) ms")
            }
            return (Seed(mean: m, deviation: d, windows: n, device: dev), "applied")
        }
    }

    public enum Mode: String, Sendable {
        /// No distribution yet.
        case cold
        /// The canceller leaves no measurable echo: every onset is the user.
        case converged
        /// Per-onset comparison with the echo-only distribution.
        case doubletalk
        /// A distribution that no fraction could fall below.
        case inseparable
    }

    /// One measurement window: the processed tap (always) and the raw tap
    /// (when it could be mapped by host time), each measured against Daniel's
    /// reference for the same span, and the share of it he filled.
    public struct Window: Sendable, Equatable {
        public var processed: EchoContamination
        public var raw: EchoContamination?
        public var fill: Double
        /// The window's micro-windows (`edgeLevels`); nil when not measured.
        public var edge: EdgeLevels?
        public init(processed: EchoContamination, raw: EchoContamination?, fill: Double, edge: EdgeLevels? = nil) {
            self.processed = processed; self.raw = raw; self.fill = fill; self.edge = edge
        }
    }

    /// The micro-windows of one window, each the processed tap's level
    /// against Daniel's reference (dB).
    public struct EdgeLevels: Sendable, Equatable {
        /// The last micro-window (what an onset's trigger ends on); nil when
        /// it holds no reference or no signal.
        public var last: Double?
        /// The loudest micro-window (what an echo-only window teaches).
        public var peak: Double?
        /// The last micro-window, and the longest echo path before it, hold
        /// nothing of Daniel's: what is heard in it cannot be his echo.
        public var lastUnreferenced: Bool
        public init(last: Double?, peak: Double?, lastUnreferenced: Bool) {
            self.last = last; self.peak = peak; self.lastUnreferenced = lastUnreferenced
        }
    }

    /// Cut a window into micro-windows of `micro` samples, aligned to its END
    /// (the trigger). Each is the processed tap's mean power against the
    /// reference's over the same span extended `lead` samples back — the
    /// longest echo path: what Daniel said then can still be arriving. No
    /// coherence (a micro-window is far shorter than one coherence block);
    /// level only. A micro-window counts only when Daniel FILLS that span at
    /// least `minFill` — the same share a window needs to measure the
    /// canceller: a ratio taken over the first instants of a sentence, with
    /// most of the span silent, is not the statistic the echo-only ones are
    /// (his own sentence starts would read as edges).
    public static func edgeLevels(processed x: [Float], reference r: [Float], micro: Int, lead: Int,
                                  minFill: Double) -> EdgeLevels {
        let n = min(x.count, r.count)
        guard micro > 0, n >= micro else { return EdgeLevels(last: nil, peak: nil, lastUnreferenced: false) }
        func power(_ v: [Float], _ a: Int, _ b: Int) -> (mean: Double, filled: Double) {
            guard b > a else { return (0, 0) }
            var e = 0.0, live = 0
            for i in a..<b where v[i] != 0 { e += Double(v[i]) * Double(v[i]); live += 1 }
            return (e / Double(b - a), Double(live) / Double(b - a))
        }
        var last: Double? = nil, peak: Double? = nil, unreferenced = false
        var end = n, first = true
        while end - micro >= 0 {
            let start = end - micro
            let ex = power(x, start, end).mean, ref = power(r, max(0, start - lead), end)
            if ref.mean > 0, ex > 0, ref.filled >= minFill {
                let g = 10 * log10(ex / ref.mean)
                if first { last = g }
                peak = max(peak ?? g, g)
            } else if first, ref.mean == 0, ex > 0, start - lead >= 0 {
                unreferenced = true
            }
            first = false
            end = start
        }
        return EdgeLevels(last: last, peak: peak, lastUnreferenced: unreferenced)
    }

    /// The energy Daniel's reference does NOT explain, relative to the
    /// reference's own energy, in dB: 10·log10((1 − f)·Ex / Er), f the
    /// coherent (linearly predictable) fraction. On an echo-only window the
    /// learned echo path predicts it; the user adds power the reference cannot
    /// predict — in any band, Daniel's own included, because it is the per-bin
    /// incoherent residual, not the level. nil when unmeasured. (The 1e-9 is
    /// a numerical floor for log10, not a threshold.)
    public static func unexplainedDb(_ c: EchoContamination) -> Double? {
        guard c.basis == "measured", let r = c.referenceToRawDb else { return nil }
        return 10 * log10(max(1 - c.coherentFraction, 1e-9)) - r
    }

    /// Echo-path energy gain of a window (Ex / Er, dB), reported.
    public static func gainDb(_ c: EchoContamination) -> Double? {
        guard c.basis == "measured", let r = c.referenceToRawDb else { return nil }
        return -r
    }

    public private(set) var policy: DoubleTalkPolicy
    public private(set) var seed: Seed?
    /// Echo-explained fraction of the PROCESSED tap, echo only (seeded).
    public private(set) var fraction: JacobsonKarels
    /// Unexplained-to-reference energy, dB, echo only: processed and raw tap.
    /// Tested from above only, and read robustly (`EchoLevel`).
    public private(set) var residualDb = EchoLevel()
    public private(set) var rawResidualDb = EchoLevel()
    /// Echo-path energy gain, dB, and the raw tap's echo-explained fraction
    /// (reported: the echo path as learned).
    public private(set) var gainDb: JacobsonKarels
    public private(set) var rawGainDb: JacobsonKarels
    public private(set) var rawFraction: JacobsonKarels
    /// The loudest micro-window of each echo-only window, dB (the edge's bar).
    public private(set) var edgeDb = EchoLevel()
    /// Live echo-only windows measured since the seed (or start).
    public private(set) var liveWindows = 0

    public init(policy: DoubleTalkPolicy, seed: Seed?) {
        self.policy = policy
        self.seed = seed
        // Each live statistic starts from a measured batch of the windows a
        // distribution needs (at least two: one window has no spread).
        let w = max(2, policy.minWindows)
        fraction = seed.map { JacobsonKarels(mean: $0.mean, deviation: $0.deviation, observations: $0.windows) }
            ?? JacobsonKarels(warmup: w)
        gainDb = JacobsonKarels(warmup: w); rawGainDb = JacobsonKarels(warmup: w); rawFraction = JacobsonKarels(warmup: w)
    }

    /// New settings; a different seed (another device, a new calibration)
    /// restarts the distributions from it.
    public mutating func update(policy p: DoubleTalkPolicy, seed s: Seed?) {
        policy = p
        if s != seed { reset(seed: s) }
    }

    /// Start over from `seed` (a new window length is a different statistic).
    public mutating func reset(seed s: Seed?) {
        self = DoubleTalkDetector(policy: policy, seed: s)
    }

    public var basis: String {
        if liveWindows >= policy.minWindows { return "learned" }
        return seed != nil ? "seeded" : "none"
    }

    public var mode: Mode {
        guard let m = fraction.mean, seed != nil || liveWindows >= policy.minWindows else { return .cold }
        let d = fraction.deviation
        if m + policy.k * d <= policy.noEchoAt { return .converged }
        return m - policy.k * d > 0 ? .doubletalk : .inseparable
    }

    /// Barge-in is decided from the signal alone.
    public var armed: Bool { mode == .converged || mode == .doubletalk }

    /// The fraction below which the onset's coherence has dropped.
    public var userBelow: Double? {
        guard mode != .cold, let m = fraction.mean else { return nil }
        return m - policy.k * fraction.deviation
    }

    /// The unexplained energy above which an onset carries power the echo
    /// path does not predict (nil until learned on live playback: the
    /// calibration ledger holds no energies).
    public var residualAbove: Double? { Self.above(residualDb, policy) }
    public var rawResidualAbove: Double? { Self.above(rawResidualDb, policy) }
    /// The micro-window level above which an onset's last instant is louder
    /// than the echo-only instants (nil until learned).
    public var edgeAbove: Double? { Self.above(edgeDb, policy) }

    private static func above(_ e: EchoLevel, _ p: DoubleTalkPolicy) -> Double? {
        guard e.observations >= p.minWindows else { return nil }
        return e.level(k: p.k, minimum: p.minWindows)?.above
    }

    /// One window of playback with the user silent. False when it does not
    /// measure the canceller (Daniel did not fill it, or it was unmeasurable).
    /// Every statistic forgets at the Jacobson/Karels rate, so the echo path
    /// is re-learned continuously (a volume, room or canceller change decays
    /// in within ~2/α windows); a graph rebuild starts a new detector.
    @discardableResult
    public mutating func observe(echoOnly w: Window) -> Bool {
        guard w.fill >= policy.minFill, w.processed.basis == "measured" else { return false }
        fraction.observe(w.processed.coherentFraction)
        if let u = Self.unexplainedDb(w.processed) { residualDb.observe(u) }
        if let g = Self.gainDb(w.processed) { gainDb.observe(g) }
        if let r = w.raw, r.basis == "measured" {
            rawFraction.observe(r.coherentFraction)
            if let u = Self.unexplainedDb(r) { rawResidualDb.observe(u) }
            if let g = Self.gainDb(r) { rawGainDb.observe(g) }
        }
        if let p = w.edge?.peak { edgeDb.observe(p) }
        liveWindows += 1
        return true
    }

    /// The decision for an onset window (nil: it could not be measured).
    ///
    /// Evidence, each against its own learned echo-only distribution:
    ///   E  the unexplained energy rose above what the echo path predicts
    ///      (processed tap; raw tap too when mapped) — the gate;
    ///   F  the echo-explained fraction fell (the coherence test).
    /// No E → echo. E with F (or E on both taps) → the user. E alone → unknown
    /// (a volume or canceller change raises the residual without breaking
    /// coherence): the speaker match decides. Before any energy has been
    /// learned (seeded, first windows) F alone decides.
    public func decide(onset w: Window?) -> DoubleTalkDecision {
        let known = mode
        var d = DoubleTalkDecision(verdict: .unknown, reason: "unmeasurable", fraction: nil, fill: w?.fill ?? 0,
                                   mean: known == .cold ? nil : fraction.mean,
                                   deviation: known == .cold ? nil : fraction.deviation,
                                   userBelow: userBelow, basis: basis)
        d.residualAbove = residualAbove
        d.rawResidualAbove = rawResidualAbove
        guard let w else { return d }
        // The edge is read on every measurable onset, whatever the verdict.
        d.edgeDb = w.edge?.last
        d.edgeAbove = edgeAbove
        if w.edge?.lastUnreferenced == true { d.edge = true }
        else if let x = d.edgeDb, let bar = d.edgeAbove { d.edge = x > bar }
        let c = w.processed
        if c.basis == "measured" { d.fraction = c.coherentFraction }
        d.residualDb = Self.unexplainedDb(c)
        d.rawResidualDb = w.raw.flatMap(Self.unexplainedDb)
        // Nothing of Daniel's in the window: it cannot be his echo.
        if c.basis == "no_reference" { d.verdict = .user; d.reason = "no_reference"; return d }
        switch known {
        case .cold: d.reason = "no_distribution"; return d
        case .converged: d.verdict = .user; d.reason = "converged"; return d
        case .inseparable, .doubletalk: break
        }
        // A window Daniel only partly filled is not the statistic the
        // distributions were learned on.
        guard w.fill >= policy.minFill else { d.reason = "partial_reference"; return d }
        guard let f = d.fraction else { return d }
        let coherenceDrop: Bool? = known == .doubletalk ? d.userBelow.map { f < $0 } : nil
        var energy: [Bool] = []
        if let x = d.residualDb, let bar = d.residualAbove { energy.append(x > bar) }
        if let x = d.rawResidualDb, let bar = d.rawResidualAbove { energy.append(x > bar) }
        if energy.isEmpty {
            guard let drop = coherenceDrop else { d.reason = "inseparable"; return d }
            (d.verdict, d.reason) = drop ? (.user, "below_echo") : (.echo, "echo_explained")
            return d
        }
        if !energy.contains(true) { d.verdict = .echo; d.reason = "residual_within_echo_path"; return d }
        if coherenceDrop == true { d.verdict = .user; d.reason = "residual_and_coherence"; return d }
        if energy.count >= 2, !energy.contains(false) { d.verdict = .user; d.reason = "residual_both_taps"; return d }
        d.reason = DoubleTalkDecision.unattributedRise
        return d
    }

    /// Samples (at `rate`) of one measurement window: `blocks` half-overlapping
    /// Welch blocks of the coherence estimator's block length — the same
    /// window for the echo-only distribution and for an onset.
    public static func measurementWindow(blocks: Int, maxDelayMs: Double, rate: Double) -> Int {
        let l = EchoContaminationEstimator.blockLength(maxDelayMs: maxDelayMs, sampleRate: rate)
        return l + (max(2, blocks) - 1) * (l / 2)
    }

    /// Whole blocks a window of `windowMs` holds at this block length, or nil
    /// when it is not a whole number of half-overlapping blocks (≥ 2).
    public static func blocks(windowMs: Double, maxDelayMs: Double, rate: Double) -> Int? {
        let l = Double(EchoContaminationEstimator.blockLength(maxDelayMs: maxDelayMs, sampleRate: rate))
        let k = (windowMs / 1000 * rate - l) / (l / 2) + 1
        let r = k.rounded()
        return abs(k - r) * (l / 2) < 1 && r >= 2 ? Int(r) : nil
    }

    /// The measurement window for a configuration: the operator's block count,
    /// else the calibration seed's window, else the default; with its basis
    /// (`configured` | `seed` | `default`).
    public static func window(config c: AudioDaemonConfig, rate: Double) -> (samples: Int, basis: String) {
        let (k, basis): (Int, String)
        if let b = c.doubleTalkBlocks { (k, basis) = (b, "configured") }
        else if let w = c.aecSeedWindowMs, let b = blocks(windowMs: w, maxDelayMs: c.echoMaxDelayMs, rate: rate) {
            (k, basis) = (b, "seed")
        } else { (k, basis) = (AudioDaemonConfig.defaultDoubleTalkBlocks, "default") }
        return (measurementWindow(blocks: k, maxDelayMs: c.echoMaxDelayMs, rate: rate), basis)
    }
}
