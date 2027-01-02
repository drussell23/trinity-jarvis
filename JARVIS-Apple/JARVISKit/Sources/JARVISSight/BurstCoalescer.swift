//  BurstCoalescer.swift
//  JARVISSight
//
//  One window's changes, told as few events: `changed` for a place the moment
//  it first changes, `settled` once when the window has been still.
//
//  The stream does not deliver a frame that shows no change, so stillness is a
//  time, not a count of frames: the owner asks again at `deadlineNs`.

public struct WindowChange: Equatable, Sendable {
    public let epoch: UInt64
    /// When it was shown.
    public let shownNs: UInt64
    public let boxes: [Box]
    /// More changed than the boxes say (too many of them, or frames were missed).
    public let whole: Bool

    public init(epoch: UInt64, shownNs: UInt64, boxes: [Box], whole: Bool = false) {
        (self.epoch, self.shownNs, self.boxes, self.whole) = (epoch, shownNs, boxes, whole)
    }
}

public enum BurstEvent: Equatable, Sendable {
    /// Places that had not changed yet in this burst.
    case changed(WindowChange)
    /// Every place the burst changed; `shownNs` is its last change.
    case settled(WindowChange)
}

public struct BurstCoalescer: Sendable {
    private struct Open {
        let epoch: UInt64, beganNs: UInt64
        var lastNs: UInt64, boxes: [Box], whole: Bool
    }

    private let settings: EventSettings.Burst
    private let maxNs: UInt64
    private var quietNs: UInt64 = 0
    private var open: Open?

    public init(_ settings: EventSettings.Burst, framesPerSecond: Int) {
        self.settings = settings
        maxNs = UInt64(settings.maxMs * 1_000_000)
        rate(framesPerSecond)
    }

    public mutating func rate(_ framesPerSecond: Int) {
        quietNs = UInt64(settings.quietFrames) * 1_000_000_000 / UInt64(framesPerSecond)
    }

    /// When the burst ends if nothing more changes. Nil: none is open.
    public var deadlineNs: UInt64? { open.map { min($0.lastNs + quietNs, $0.beganNs + maxNs) } }

    /// The burst's end, if it is over at *nowNs*.
    public mutating func settle(nowNs: UInt64) -> BurstEvent? {
        guard let burst = open, let due = deadlineNs, nowNs >= due else { return nil }
        open = nil
        return .settled(WindowChange(epoch: burst.epoch, shownNs: burst.lastNs, boxes: burst.boxes, whole: burst.whole))
    }

    public mutating func took(_ change: WindowChange) -> [BurstEvent] {
        let boxes = Box.merged(change.boxes, maxWaste: settings.maxWaste)
        guard change.whole || !boxes.isEmpty else { return settle(nowNs: change.shownNs).map { [$0] } ?? [] }
        if let burst = open, burst.epoch != change.epoch { return begin(change, [], whole: true) }   // another filter
        let ended = settle(nowNs: change.shownNs).map { [$0] } ?? []
        guard var burst = open else { return ended + begin(change, boxes, whole: change.whole) }
        let new = boxes.filter { box in !burst.boxes.contains { $0.contains(box) } }
        let told = burst.whole || (new.isEmpty && !change.whole)
        burst.whole = burst.whole || change.whole
        burst.lastNs = max(burst.lastNs, change.shownNs)
        burst.boxes = burst.whole ? [] : Box.merged(burst.boxes + new, maxWaste: settings.maxWaste)
        open = burst
        return told ? [] : [.changed(WindowChange(epoch: change.epoch, shownNs: change.shownNs,
                                                  boxes: change.whole ? [] : new, whole: change.whole))]
    }

    /// Nothing more is told of what was open: the window is gone, or no one may look.
    public mutating func forget() { open = nil }

    private mutating func begin(_ change: WindowChange, _ boxes: [Box], whole: Bool) -> [BurstEvent] {
        let said = WindowChange(epoch: change.epoch, shownNs: change.shownNs, boxes: whole ? [] : boxes, whole: whole)
        open = Open(epoch: change.epoch, beganNs: change.shownNs, lastNs: change.shownNs, boxes: said.boxes, whole: whole)
        return [.changed(said)]
    }
}
