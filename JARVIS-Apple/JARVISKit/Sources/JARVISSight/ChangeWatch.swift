//  ChangeWatch.swift
//  JARVISSight
//
//  From what the screen drew to what is worth telling. Each new picture is
//  given while its pixels are there: the changed places are hashed at once, and
//  only places, times and hashes are kept.
//
//  Called on the capture's queue and by its own timer: the lock is held for one
//  of them at a time, and what is told comes in order.

import Foundation

public struct DrawnChange: Sendable {
    public let change: WindowChange
    /// The picture's size, in points.
    public let width, height: Double

    public init(change: WindowChange, width: Double, height: Double) {
        (self.change, self.width, self.height) = (change, width, height)
    }

    var all: Box { Box(x: 0, y: 0, width: width, height: height) }
}

/// A new picture's pixels, asked about while they are there.
public protocol Picture {
    /// The exact hash of a place; nil when the picture has none of it.
    func hash(_ place: Box) -> UInt64?
    /// Whether the place is within *levels* of what was last told of it.
    func isNoise(_ place: Box, levels: Int) -> Bool
    /// The place is told of.
    func keep(_ place: Box)
}

public final class ChangeWatch: @unchecked Sendable {
    public typealias After = @Sendable (_ ms: Double, _ work: @escaping @Sendable () -> Void) -> Void

    private let settings: EventSettings
    private let clock: @Sendable () -> UInt64
    private let after: After
    private let tell: @Sendable (ScreenDelta) -> Void
    private let lock = NSLock()
    private var history: RegionHistory                 // all below: guarded by `lock`
    private var burst: BurstCoalescer
    private var epoch: UInt64 = 0
    private var waits = false                          // a timer is on its way

    /// *clock*: now, on the clock the pictures are stamped with.
    public init(_ settings: EventSettings, framesPerSecond: Int, clock: @escaping @Sendable () -> UInt64,
                after: @escaping After, tell: @escaping @Sendable (ScreenDelta) -> Void) {
        (self.settings, self.clock, self.after, self.tell) = (settings, clock, after, tell)
        history = RegionHistory(settings)
        burst = BurstCoalescer(settings.burst, framesPerSecond: framesPerSecond)
    }

    public func drew(_ drawn: DrawnChange, _ picture: some Picture) {
        lock.withLock {
            let change = drawn.change
            let anew = change.epoch != epoch               // what was told under another filter says nothing here
            if anew { (history, epoch) = (RegionHistory(settings), change.epoch) }
            let content = places(drawn).filter { place in
                if !anew && picture.isNoise(place, levels: settings.regions.noiseLevels) { return false }
                guard let seen = picture.hash(place) else { return false }
                let kind = history.took(RegionLook(box: place, hash: seen, atNs: change.shownNs),
                                        windowArea: drawn.all.area)
                return isContent(kind, place, change)
            }
            content.forEach(picture.keep)
            let whole = change.whole && !content.isEmpty
            for event in burst.took(WindowChange(epoch: epoch, shownNs: change.shownNs, boxes: content, whole: whole)) {
                tell(event.delta)
            }
            wait()
        }
    }

    public func rate(_ framesPerSecond: Int) { lock.withLock { burst.rate(framesPerSecond) } }

    /// The changed places, those within a video as the video's own.
    private func places(_ drawn: DrawnChange) -> [Box] {
        guard !drawn.change.whole else { return [drawn.all] }
        var playing: [Box] = [], others: [Box] = []
        for box in drawn.change.boxes {
            guard let video = history.playing.first(where: { $0.contains(box) }) else { others.append(box); continue }
            if !playing.contains(video) { playing.append(video) }
        }
        return playing + Box.merged(others, maxWaste: settings.burst.maxWaste)
    }

    private func isContent(_ kind: RegionKind, _ place: Box, _ change: WindowChange) -> Bool {
        let here = WindowChange(epoch: change.epoch, shownNs: change.shownNs, boxes: [place])
        switch kind {
        case .content: return true
        case .periodic(report: true): tell(ScreenDelta(.periodic, here))
        case .media(report: true): tell(ScreenDelta(.media, here))
        default: break
        }
        return false
    }

    /// One timer at a time, for the end of the open burst.
    private func wait() {
        guard !waits, let due = burst.deadlineNs else { return }
        waits = true
        let now = clock()
        after(due > now ? Double(due - now) / 1e6 : 0) { [weak self] in self?.rung() }
    }

    private func rung() {
        lock.withLock {
            waits = false
            if let ended = burst.settle(nowNs: clock()) { tell(ended.delta) }
            wait()
        }
    }
}
