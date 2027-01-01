//
//  RawFeed.swift
//  JARVISAudio
//
//  The raw feed's health: how far behind the processed feed it is, whether
//  that is still what this route started with, and when it may be restarted.
//
//  2026-12-27..31: inside one run the raw feed fell behind in whole 64 ms
//  steps, to 3 s, and every turn waited that long for its audio. A new daemon
//  starts at -20.7 ms; a new raw client alone does not (2027-01-01), so that is
//  for a feed that has stopped, and a late one is `AudioSync.swift`'s. Nothing here is written to disk: a saved
//  delay is what made the next runs cut the room instead of the speech.

import Foundation

/// `audio_frontend.raw_feed` in the policy. The values here are the daemon's
/// own, for a policy that names none; the policy says what each one is for.
public struct RawFeedSettings: Sendable, Equatable {
    public var baselineReadings = 5.0
    public var madFactor = 4.0
    public var steadyMs = 10.0
    public var searchMs = 4000.0
    public var envelopeHopMs = 10.0
    public var minCorrPsr = 3.5
    public var minSnrDb = 10.0
    public var minSpeechFraction = 0.3
    public var restartMaxPerWindow = 3.0
    public var restartWindowS = 600.0
    public var restartBackoffBaseS = 2.0
    public var restartBackoffCapS = 120.0
    /// The most each way of connecting a microphone may delay the raw feed;
    /// `other` for one not named.
    public var transportMaxMs: [String: Double] = ["built_in": 100, "usb": 200, "bluetooth": 600, "other": 600]

    public init() {}

    nonisolated(unsafe) static let numbers: [(String, WritableKeyPath<RawFeedSettings, Double>)] = [
        ("BASELINE_READINGS", \.baselineReadings), ("MAD_FACTOR", \.madFactor),
        ("STEADY_MS", \.steadyMs), ("SEARCH_MS", \.searchMs), ("ENVELOPE_HOP_MS", \.envelopeHopMs),
        ("MIN_CORR_PSR", \.minCorrPsr), ("MIN_SNR_DB", \.minSnrDb),
        ("MIN_SPEECH_FRACTION", \.minSpeechFraction),
        ("RESTART_MAX_PER_WINDOW", \.restartMaxPerWindow), ("RESTART_WINDOW_S", \.restartWindowS),
        ("RESTART_BACKOFF_BASE_S", \.restartBackoffBaseS), ("RESTART_BACKOFF_CAP_S", \.restartBackoffCapS)]

    /// `maxDriftMs`: `audio_sync.restart_both_threshold_ms`.
    public func policy(transport: String, maxDriftMs: Double) -> RawFeedPolicy {
        RawFeedPolicy(maxDriftMs: maxDriftMs, transportMaxMs: transportMaxMs[transport] ?? transportMaxMs["other"] ?? maxDriftMs,
                      baselineReadings: Int(baselineReadings), madFactor: madFactor, steadyMs: steadyMs)
    }

    public var breaker: RestartBreaker {
        RestartBreaker(maxPerWindow: Int(restartMaxPerWindow), windowSeconds: restartWindowS,
                       baseSeconds: restartBackoffBaseS, capSeconds: restartBackoffCapS)
    }
}

/// `audio_frontend.raw_feed` in the policy, for one route.
public struct RawFeedPolicy: Sendable, Equatable {
    /// How far the delay may move from where the route started.
    public var maxDriftMs: Double
    /// The most this way of connecting a microphone can delay it.
    public var transportMaxMs: Double
    /// How many of the latest steady readings the starting delay is the median of.
    public var baselineReadings: Int
    /// A reading joins them within this many median deviations, and always within `steadyMs`.
    public var madFactor: Double
    public var steadyMs: Double

    public init(maxDriftMs: Double, transportMaxMs: Double, baselineReadings: Int, madFactor: Double, steadyMs: Double) {
        self.maxDriftMs = maxDriftMs; self.transportMaxMs = transportMaxMs
        self.baselineReadings = max(1, baselineReadings); self.madFactor = madFactor; self.steadyMs = steadyMs
    }
}

/// Why the raw feed is not what it was.
public struct RawFeedFault: Sendable, Equatable {
    public enum Reason: String, Sendable { case drifted, outOfBounds = "out_of_bounds" }
    public var reason: Reason
    public var lagMs: Double
    /// Where the route started; nil before any steady reading.
    public var baselineMs: Double?
    public var limitMs: Double
}

/// One raw feed's delay, from its start to its restart.
public struct RawFeedTracker: Sendable {
    public let policy: RawFeedPolicy
    /// The delay in force: the last one measured. A real delay is followed
    /// until the restart, so that a voice check still gets the speech.
    public private(set) var lagMs: Double
    public private(set) var measured = false
    private var steady: [Double] = []

    public init(policy: RawFeedPolicy, startMs: Double) { self.policy = policy; lagMs = startMs }

    public var baselineMs: Double? { steady.isEmpty ? nil : Self.median(steady) }

    /// A delay measured on a turn. A fault: this feed is not what it was.
    public mutating func observe(_ ms: Double) -> RawFeedFault? {
        lagMs = ms
        measured = true
        let base = baselineMs
        if abs(ms) > policy.transportMaxMs {
            return RawFeedFault(reason: .outOfBounds, lagMs: ms, baselineMs: base, limitMs: policy.transportMaxMs)
        }
        if let base, abs(ms - base) > policy.maxDriftMs {
            return RawFeedFault(reason: .drifted, lagMs: ms, baselineMs: base, limitMs: policy.maxDriftMs)
        }
        if isSteady(ms) { steady = Array((steady + [ms]).suffix(policy.baselineReadings)) }
        return nil
    }

    /// Whether `ms` is one more reading of the same delay. A 64 ms step is
    /// not: it must never pull the baseline along with it.
    private func isSteady(_ ms: Double) -> Bool {
        guard let base = baselineMs else { return true }
        let deviation = Self.median(steady.map { abs($0 - base) })
        return abs(ms - base) <= max(policy.steadyMs, policy.madFactor * deviation)
    }

    static func median(_ x: [Double]) -> Double {
        let s = x.sorted(), mid = s.count / 2
        return s.count % 2 == 1 ? s[mid] : (s[mid - 1] + s[mid]) / 2
    }
}

/// When a restart may be made: each sooner after the last costs a longer wait,
/// and past `maxPerWindow` none is, until the window has moved on.
public struct RestartBreaker: Sendable {
    public enum Verdict: Equatable, Sendable { case go, wait(seconds: Double), degraded(seconds: Double) }

    public var maxPerWindow: Int
    public var windowSeconds: Double
    public var baseSeconds: Double
    public var capSeconds: Double
    private var made: [Double] = []

    public init(maxPerWindow: Int, windowSeconds: Double, baseSeconds: Double, capSeconds: Double) {
        self.maxPerWindow = max(1, maxPerWindow); self.windowSeconds = windowSeconds
        self.baseSeconds = baseSeconds; self.capSeconds = capSeconds
    }

    /// Asked at `now` (seconds, any monotonic clock); `go` counts as made.
    public mutating func ask(_ now: Double) -> Verdict {
        made.removeAll { now - $0 >= windowSeconds }
        if made.count >= maxPerWindow { return .degraded(seconds: made[0] + windowSeconds - now) }
        if let last = made.last {
            let ready = last + min(capSeconds, baseSeconds * pow(2, Double(made.count - 1)))
            if now < ready { return .wait(seconds: ready - now) }
        }
        made.append(now)
        return .go
    }
}

/// Whether a cut of the raw feed holds speech, or the room.
public struct SliceSpeech: Equatable, Sendable {
    /// The voiced part's typical level over the room's, dB.
    public var snrDb: Double
    /// How much of the voiced part stands `minSnrDb` over the room.
    public var fraction: Double

    /// `levels` of the cut, its pre-roll included; `voiced` as hop ranges of it.
    public static func measure(cut: [Float], voiced: [Range<Int>], minSnrDb: Double) -> SliceSpeech? {
        let said = voiced.flatMap { cut[$0.clamped(to: cut.indices)] }.map(Double.init)
        let around = cut.map(Double.init).sorted()
        guard !said.isEmpty else { return nil }
        let floor = around[around.count / 10]                        // the quietest tenth: the room between words
        let loud = said.filter { $0 - floor >= minSnrDb }.count
        return SliceSpeech(snrDb: RawFeedTracker.median(said) - floor, fraction: Double(loud) / Double(said.count))
    }
}
