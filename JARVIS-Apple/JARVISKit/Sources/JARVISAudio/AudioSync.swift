//
//  AudioSync.swift
//  JARVISAudio
//
//  A raw feed that falls behind while it keeps delivering: when both
//  microphone clients are restarted, what the first turn afterwards says of
//  it, how long a turn waits for its raw audio, and what is kept to tell which
//  feed moved.
//
//  2027-01-01: the raw feed went from -20.7 to 555.4 ms behind in 64 ms steps
//  while every block reached us within 15 ms of its stamp. Restarting only the
//  raw client left the delay where it was, 7 times of 7, so it is held by
//  something that outlives that client; a new daemon starts at -20.7 ms. What
//  a restart of both does inside a running one is not known: the first turn
//  after it is asked.
//
//  Judgements only: no audio, no clock but the one given, no disk.

import Foundation

/// `audio_frontend.audio_sync` in the policy, which says what each one is for.
/// The values here are the daemon's own, for a policy that names none.
public struct AudioSyncSettings: Sendable, Equatable {
    public var restartBothThresholdMs = 120.0
    public var confirmTurns = 2.0
    public var minQuietBeforeRestartS = 5.0
    public var teardownSettleMs = 500.0
    public var clearedTolMs = 10.0
    public var searchMarginMs = 500.0
    public var turnWaitBaseMs = 500.0
    public var turnWaitMarginMs = 150.0
    public var turnWaitHardCapMs = 2000.0
    public var stepMs = 40.0
    public var evidenceEvents = 64.0
    public var echoProbeMs = 1000.0
    public var echoSearchMs = 1500.0

    public init() {}

    nonisolated(unsafe) static let numbers: [(String, WritableKeyPath<AudioSyncSettings, Double>)] = [
        ("RESTART_BOTH_THRESHOLD_MS", \.restartBothThresholdMs), ("CONFIRM_TURNS", \.confirmTurns),
        ("MIN_QUIET_BEFORE_RESTART_S", \.minQuietBeforeRestartS), ("TEARDOWN_SETTLE_MS", \.teardownSettleMs),
        ("CLEARED_TOL_MS", \.clearedTolMs), ("SEARCH_MARGIN_MS", \.searchMarginMs),
        ("TURN_WAIT_BASE_MS", \.turnWaitBaseMs), ("TURN_WAIT_MARGIN_MS", \.turnWaitMarginMs),
        ("TURN_WAIT_HARD_CAP_MS", \.turnWaitHardCapMs), ("STEP_MS", \.stepMs), ("EVIDENCE_EVENTS", \.evidenceEvents),
        ("ECHO_PROBE_MS", \.echoProbeMs), ("ECHO_SEARCH_MS", \.echoSearchMs)]

    /// How long a turn may wait for its raw audio, `delayMs` being the delay in force.
    public func turnWaitMs(delayMs: Double) -> Double {
        min(turnWaitHardCapMs, turnWaitBaseMs + max(0, delayMs) + turnWaitMarginMs)
    }
}

/// Whether both microphone clients need restarting, and whether it helped.
public struct FeedSync: Sendable {
    public enum State: String, Sendable {
        case healthy, restartPending = "restart_pending", restartingBoth = "restarting_both"
        case verifyingReset = "verifying_reset", adaptiveTrackOnly = "adaptive_track_only"
    }
    public enum Outcome: Equatable, Sendable { case cleared(beforeMs: Double), persisted(beforeMs: Double) }

    public var settings: AudioSyncSettings
    public private(set) var state = State.healthy
    /// Where the feed started and how far behind it is, as last measured before the restart.
    private var before: (baselineMs: Double?, lagMs: Double)?
    private var faults = 0
    /// The turn last counted: one is measured twice when its first cut was wrong.
    private var turn: UInt64?
    public private(set) var route: String?

    public init(settings: AudioSyncSettings) { self.settings = settings }

    /// Where the first turn after the restart may be: as at the start, or as before it.
    public var expectedMs: [Double] {
        guard state == .verifyingReset, let before else { return [] }
        return [before.baselineMs, before.lagMs].compactMap { $0 }
    }

    /// The clients were built for `route`. Another route is other hardware: nothing is known of it.
    public mutating func attached(route new: String) {
        if new != route { self = FeedSync(settings: settings) }
        route = new
    }

    /// One turn's measurement. What it says of a restart, when it was the first after one.
    @discardableResult
    public mutating func observe(_ r: TapAlignmentReport, transportMaxMs: Double) -> Outcome? {
        guard r.residualMs != nil else { return nil }                                // not found: nothing measured
        switch state {
        case .healthy, .restartPending: confirm(r); return nil
        case .verifyingReset: return verify(r.alignmentMs, transportMaxMs)
        case .restartingBoth, .adaptiveTrackOnly: return nil
        }
    }

    private mutating func confirm(_ r: TapAlignmentReport) {
        guard r.fault != nil else { state = .healthy; faults = 0; return }           // in step again by itself
        if r.turn != turn { faults += 1 }
        turn = r.turn
        before = (r.baselineMs, r.alignmentMs)
        if Double(faults) >= settings.confirmTurns { state = .restartPending }
    }

    private mutating func verify(_ lagMs: Double, _ transportMaxMs: Double) -> Outcome? {
        guard let before else { return nil }
        let cleared = before.baselineMs.map { abs(lagMs - $0) <= settings.clearedTolMs } ?? (abs(lagMs) <= transportMaxMs)
        state = cleared ? .healthy : .adaptiveTrackOnly
        faults = 0
        return cleared ? .cleared(beforeMs: before.lagMs) : .persisted(beforeMs: before.lagMs)
    }

    /// The pending restart is made now; false when none is pending.
    public mutating func begin() -> Bool {
        guard state == .restartPending else { return false }
        state = .restartingBoth
        return true
    }

    /// Both old clients are gone: the next turn is asked whether that helped.
    public mutating func rebuilt() {
        if state == .restartingBoth { state = .verifyingReset }
    }
}

/// What the daemon itself knows of whether the microphone may be let go of for
/// a moment. What it cannot know (a command running, a follow-up that needs no
/// name, a voice being checked) the backend is asked for.
public struct QuietMoment: Equatable, Sendable {
    /// Since anything was heard; nil while a turn is open, waiting for its audio or being measured.
    public var heardAgoS: Double?
    /// A line is playing or paused; one is waiting or being rendered.
    public var line: Bool, queued: Bool
    /// An onset over JARVIS's voice still waits for its verdict.
    public var onset: Bool
    public var floor: Bool

    /// Why not now; nil when nothing stands in the way.
    public func blockedBy(minQuietS: Double) -> String? {
        if floor { return "user_holds_floor" }
        if line || queued { return "speaking" }
        if onset { return "onset_undecided" }
        guard let heardAgoS else { return "turn_in_flight" }
        return heardAgoS < minQuietS ? "heard_lately" : nil
    }
}

/// How a restart of both clients went.
public struct RestartReport: Equatable, Sendable {
    /// Both old engines were gone before the settle time began.
    public var enginesReleased: Bool
    /// The microphone was still in use after it (by another app, or by what
    /// holds the delay); nil where that cannot be read.
    public var microphoneStillOpen: Bool?
    public var awayMs: Double
}

/// JARVIS's own voice, looked for in both feeds: how long after it was played
/// each one heard it. The processed feed has it cancelled, and mostly says nil.
public struct EchoArrival: Codable, Equatable, Sendable {
    public var rawMs: Double?, rawPsr: Double?, processedMs: Double?, processedPsr: Double?
    enum CodingKeys: String, CodingKey {
        case rawMs = "raw_ms", rawPsr = "raw_psr", processedMs = "processed_ms", processedPsr = "processed_psr"
    }
    /// The delays found, as an event's numbers.
    var numbers: [String: Double] { ["raw_ms": rawMs, "processed_ms": processedMs].compactMapValues { $0 } }
}

/// The delay moved between two turns, and what was noted since the one before.
public struct RawFeedStep: Equatable, Sendable {
    public struct Event: Equatable, Sendable { public var kind: String, detail: String, numbers: [String: Double], agoMs: Double }
    public var fromMs: Double, toMs: Double, sinceMs: Double
    public var events: [Event]

    var frame: [String: Any] {
        ["type": "raw_feed_step", "from_ms": fromMs, "to_ms": toMs, "since_ms": sinceMs,
         "events": events.map { ["kind": $0.kind, "detail": $0.detail, "ago_ms": $0.agoMs].merging($0.numbers) { a, _ in a } }]
    }
}

/// The latest things that could move a feed. Written from notifications and
/// after turns, never from a capture callback.
public struct AudioEvidence: Sendable {
    private struct Noted: Sendable { var kind: String, detail: String, numbers: [String: Double], at: UInt64 }
    private let stepMs: Double
    private let limit: Int
    private var noted: [Noted] = []
    private var last: (lagMs: Double, at: UInt64)?

    public init(stepMs: Double, limit: Int) { self.stepMs = stepMs; self.limit = limit }

    public mutating func note(_ kind: String, _ detail: String = "", numbers: [String: Double] = [:], at: UInt64) {
        noted = Array((noted + [Noted(kind: kind, detail: detail, numbers: numbers, at: at)]).suffix(limit))
    }

    /// A new feed's first reading has not moved from the old one's last.
    public mutating func newFeed() { last = nil }

    /// A turn's delay; the step, when it moved `stepMs` or more since the turn before.
    public mutating func measured(_ lagMs: Double, at: UInt64) -> RawFeedStep? {
        defer { last = (lagMs, at) }
        guard let last, abs(lagMs - last.lagMs) >= stepMs else { return nil }
        return RawFeedStep(fromMs: last.lagMs, toMs: lagMs, sinceMs: HostClock.seconds(from: last.at, to: at) * 1000,
                           events: noted.filter { $0.at >= last.at }.map {
            .init(kind: $0.kind, detail: $0.detail, numbers: $0.numbers, agoMs: HostClock.seconds(from: $0.at, to: at) * 1000)
        })
    }
}

/// Heat and Low Power Mode changes, as macOS announces them.
final class PowerNotices: @unchecked Sendable {
    // @unchecked: the tokens are set once, in init, and only read after.
    private let center: NotificationCenter
    private var tokens: [NSObjectProtocol] = []

    init(center: NotificationCenter = .default, _ changed: @escaping @Sendable (_ kind: String, _ detail: String) -> Void) {
        self.center = center
        let watch = { (name: Notification.Name, kind: String, detail: @escaping @Sendable () -> String) in
            center.addObserver(forName: name, object: nil, queue: nil) { _ in changed(kind, detail()) }
        }
        tokens = [
            watch(ProcessInfo.thermalStateDidChangeNotification, "thermal") { Self.named(ProcessInfo.processInfo.thermalState) },
            watch(.NSProcessInfoPowerStateDidChange, "low_power") { ProcessInfo.processInfo.isLowPowerModeEnabled ? "on" : "off" }]
    }

    deinit { tokens.forEach(center.removeObserver) }

    static func named(_ state: ProcessInfo.ThermalState) -> String {
        switch state {
        case .nominal: return "nominal"
        case .fair: return "fair"
        case .serious: return "serious"
        case .critical: return "critical"
        @unknown default: return "unknown"
        }
    }
}
