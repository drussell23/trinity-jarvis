//  Lifecycle.swift
//  JARVISSight
//
//  When the screen stream may be believed. A stream is LIVE only once it has a
//  picture taken under the filter that is confirmed now: until then what the
//  ring holds shows an older filter's screen, or nothing.
//
//      ready ── asked ──▶ applying ── began ──▶ seekingSeed ── its own frame ──▶ live
//                            ▲                      │                            │
//                            └────────────── asked for a new filter ─────────────┘
//      any but ready ── failure ──▶ failed(reason) ── stop ──▶ ready
//
//  The first picture under a filter can overtake the word that the filter is
//  confirmed (they come on different queues). While a change is being applied
//  such a picture is remembered, and counts once its filter is confirmed.
//
//  ScreenCaptureKit delivers a picture only when the screen changes, so a still
//  screen would never leave `seekingSeed`. After a short wait a seed picture is
//  asked for, through the same filter; none in time is a failure with a reason,
//  never another way of capturing.
//
//  Pure: it is told what happened and answers what to do. Every event names the
//  stream and filter it is about, so nothing late is taken for something new.

/// One filter of one stream. The stream's number is never used again.
public struct StreamMark: Hashable, Comparable, Sendable {
    public let stream: UInt64
    public let epoch: UInt64

    public init(stream: UInt64, epoch: UInt64) {
        self.stream = stream
        self.epoch = epoch
    }

    public static func < (a: StreamMark, b: StreamMark) -> Bool { (a.stream, a.epoch) < (b.stream, b.epoch) }
}

/// Why there is no picture. Closed: whoever asked is told one of these.
public enum SightReason: String, CaseIterable, Sendable {
    case permissionMissing = "TCC_PERMISSION_MISSING"
    case everythingExcluded = "FILTER_EXCLUDED_ALL_WINDOWS"
    case stillScreenNoSeed = "STILL_SCREEN_NO_SEED"
    case streamError = "SCK_STREAM_ERROR"
    /// The user pressed macOS's own stop control. Never answered by starting again.
    case userStopped = "USER_STOPPED"
    case ringEpochMismatch = "RING_EPOCH_MISMATCH"
}

public enum SightState: Equatable, Sendable {
    case ready
    /// A stream or a new filter was asked for and is not confirmed yet.
    case applying(StreamMark)
    case seekingSeed(StreamMark)
    case live(StreamMark)
    case failed(SightReason)
}

public enum SightEvent: Sendable {
    /// A new stream (its number, epoch 0), or another filter for the one
    /// that runs (its mark now).
    case asked(StreamMark)
    /// The stream runs, or its new filter is confirmed. *tightening*: the
    /// filter now hides something it showed.
    case began(StreamMark, tightening: Bool)
    case frame(StreamMark)
    case seedDue(StreamMark)
    case gaveUp(StreamMark)
    case failed(StreamMark, SightReason)
    case stop
}

public enum SightAction: Equatable, Sendable {
    case seedAfter(StreamMark, ms: Double)
    case giveUpAfter(StreamMark, ms: Double)
    case takeSeed(StreamMark)
    case stopStream
}

public struct SightLifecycle: Sendable {
    public private(set) var state: SightState = .ready
    private let settings: SeedSettings
    private var newest: StreamMark?                    // kept through a stop: a mark never comes back
    private var early: StreamMark?                     // a picture that came before its filter's confirmation

    public init(settings: SeedSettings) { self.settings = settings }

    /// The stream being watched; nil when none runs.
    var mark: StreamMark? {
        switch state {
        case .applying(let mark), .seekingSeed(let mark), .live(let mark): return mark
        case .ready, .failed: return nil
        }
    }

    public mutating func handle(_ event: SightEvent) -> [SightAction] {
        switch event {
        case .asked(let mark): return ask(mark)
        case .began(let mark, let tightening): return begin(mark, tightening)
        case .frame(let mark): return picture(mark)
        case .seedDue(let mark): return state == .seekingSeed(mark) ? [.takeSeed(mark)] : []
        case .gaveUp(let mark): return state == .seekingSeed(mark) ? fail(.stillScreenNoSeed) : []
        case .failed(let mark, let reason): return mark == self.mark ? fail(reason) : []
        case .stop: return stop()
        }
    }

    private mutating func ask(_ mark: StreamMark) -> [SightAction] {
        if case .failed = state { return [] }
        guard mark == self.mark || (self.mark == nil && mark.stream > newest?.stream ?? 0) else { return [] }
        newest = mark
        state = .applying(mark)
        return []
    }

    private mutating func begin(_ mark: StreamMark, _ tightening: Bool) -> [SightAction] {
        guard case .applying(let before) = state, mark.stream == before.stream, mark > before else { return [] }
        newest = mark
        if early == mark { state = .live(mark); return [] }
        state = .seekingSeed(mark)
        return [tightening ? .takeSeed(mark) : .seedAfter(mark, ms: settings.delayMs),
                .giveUpAfter(mark, ms: settings.frameTimeoutMs)]
    }

    private mutating func picture(_ mark: StreamMark) -> [SightAction] {
        guard let now = self.mark, mark >= now else { return [] }
        if case .applying = state { early = mark; return [] }
        guard mark == now else { return fail(.ringEpochMismatch) }
        state = .live(mark)
        return []
    }

    private mutating func fail(_ reason: SightReason) -> [SightAction] {
        state = .failed(reason)
        return [.stopStream]
    }

    private mutating func stop() -> [SightAction] {
        defer { state = .ready }
        return mark == nil ? [] : [.stopStream]
    }
}
