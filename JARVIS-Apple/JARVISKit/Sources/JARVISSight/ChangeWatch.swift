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

/// What a picture showed: each changed place and its hash, nil when it was held back.
private struct Seen {
    let change: WindowChange, area: Double
    /// When it was looked at.
    let atNs: UInt64
    let places: [(box: Box, hash: UInt64?)]
}

public final class ChangeWatch: @unchecked Sendable {
    public typealias After = @Sendable (_ ms: Double, _ work: @escaping @Sendable () -> Void) -> Void

    private let settings: EventSettings
    private let clock: @Sendable () -> UInt64
    private let after: After
    private let tell: @Sendable (ScreenDelta) -> Void
    private let ask: @Sendable () -> Void
    private let answerNs: UInt64
    private let lock = NSLock()
    private var history: RegionHistory                 // all below: guarded by `lock`
    private var burst: BurstCoalescer
    private var epoch: UInt64 = 0
    private var waits = false                          // a timer is on its way
    private var pace: Int                              // pictures a second
    private var hidden: HiddenPlaces
    private var held: [Seen] = []                      // seen, and not judged yet
    private var askedNs: UInt64?                       // when a new reading was asked for and has not come
    private var withheld: [Withheld: BurstCoalescer] = [:]

    /// *clock*: now, on the clock the pictures are stamped with. *ask*: what is hidden must be read again.
    public init(_ settings: EventSettings, framesPerSecond: Int, clock: @escaping @Sendable () -> UInt64,
                after: @escaping After, tell: @escaping @Sendable (ScreenDelta) -> Void, ask: @escaping @Sendable () -> Void) {
        (self.settings, self.clock, self.after, self.tell, self.ask) = (settings, clock, after, tell, ask)
        (pace, answerNs) = (framesPerSecond, UInt64(settings.hidden.answerMs * 1_000_000))
        hidden = HiddenPlaces(maxAgeMs: settings.hidden.maxAgeMs)
        history = RegionHistory(settings)
        burst = BurstCoalescer(settings.burst, framesPerSecond: framesPerSecond)
    }

    public func drew(_ drawn: DrawnChange, _ picture: some Picture) {
        lock.withLock {
            let change = drawn.change
            let anew = change.epoch != epoch               // what was told under another filter says nothing here
            if anew { startOver(change.epoch) }
            let seen = Seen(change: change, area: drawn.all.area, atNs: clock(), places: places(drawn).compactMap { place in
                if hidden.known(place) != nil { return (place, nil) }     // held back: not looked at
                if !anew && picture.isNoise(place, levels: settings.regions.noiseLevels) { return nil }
                return picture.hash(place).map { (place, $0) }
            })
            if hidden.isFresh(change.shownNs) { admit(seen).forEach(picture.keep) } else { hold(seen) }
            wait()
        }
    }

    /// The places whose content is held back from now on.
    public func hide(_ set: HiddenSet) {
        lock.withLock {
            guard hidden.took(set) else { return }
            askedNs = nil
            if set.secureInput { history.forget() }
            set.places.forEach { history.forget(under: $0.box) }           // nothing of them is kept
            while let first = held.first, hidden.isFresh(first.change.shownNs) { admit(held.removeFirst()) }
        }
    }

    public func rate(_ framesPerSecond: Int) {
        lock.withLock {
            pace = framesPerSecond
            burst.rate(framesPerSecond)
            for why in withheld.keys { withheld[why]?.rate(framesPerSecond) }
        }
    }

    private func startOver(_ epoch: UInt64) {
        (history, self.epoch, held, withheld) = (RegionHistory(settings), epoch, [], [:])
    }

    /// Tells what may be told of a picture, and that something is held back; the places told of.
    @discardableResult
    private func admit(_ seen: Seen) -> [Box] {
        let change = seen.change
        var back: [Withheld: [Box]] = [:]
        let content = seen.places.filter { place, hash in
            if let why = hidden.why(place, at: change.shownNs) { back[why, default: []].append(place); return false }
            guard let hash else { return false }
            return isContent(history.took(RegionLook(box: place, hash: hash, atNs: change.shownNs), windowArea: seen.area),
                             place, change)
        }.map(\.box)
        let whole = change.whole && !content.isEmpty
        for event in burst.took(WindowChange(epoch: epoch, shownNs: change.shownNs, boxes: content, whole: whole)) {
            tell(event.delta)
        }
        for why in Withheld.allCases { if let boxes = back[why] { tellOf(boxes, why, change) } }
        return content
    }

    /// Once a burst: where, and why nothing more is said.
    private func tellOf(_ boxes: [Box], _ why: Withheld, _ change: WindowChange) {
        let there = WindowChange(epoch: change.epoch, shownNs: change.shownNs, boxes: boxes, whole: change.whole)
        for case .changed(let new) in withheld[why, default: BurstCoalescer(settings.burst, framesPerSecond: pace)].took(there) {
            tell(ScreenDelta(.withheld, new, why: why))
        }
    }

    /// Until what is hidden is read again. Past the bound the oldest is not waited for any longer.
    private func hold(_ seen: Seen) {
        held.append(seen)
        if held.count > settings.regions.maxRegions { admit(held.removeFirst()) }
        let now = seen.atNs
        if askedNs.map({ now >= $0 + answerNs }) ?? true { askedNs = now; ask() }
    }

    /// Nobody answered in time: what waits is held back.
    private func letGo(_ now: UInt64) {
        while let first = held.first, now >= first.atNs + answerNs { admit(held.removeFirst()) }
    }

    /// The changed places, those within a video as the video's own.
    private func places(_ drawn: DrawnChange) -> [Box] {
        guard !drawn.change.whole else { return [drawn.all] }
        var playing: [Box] = [], others: [Box] = [], back: [Box] = []
        for box in drawn.change.boxes {
            guard hidden.known(box) == nil else { back.append(box); continue }   // not joined to what may be told
            guard let video = history.playing.first(where: { $0.contains(box) }) else { others.append(box); continue }
            if !playing.contains(video) { playing.append(video) }
        }
        return playing + Box.merged(others, maxWaste: settings.burst.maxWaste) + Box.merged(back, maxWaste: settings.burst.maxWaste)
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

    /// One timer at a time: for the end of the open burst, or of the wait for an answer.
    private func wait() {
        guard !waits, let due = [burst.deadlineNs, held.first.map { $0.atNs + answerNs }].compactMap({ $0 }).min() else { return }
        waits = true
        let now = clock()
        after(due > now ? Double(due - now) / 1e6 : 0) { [weak self] in self?.rung() }
    }

    private func rung() {
        lock.withLock {
            waits = false
            letGo(clock())
            if let ended = burst.settle(nowNs: clock()) { tell(ended.delta) }
            wait()
        }
    }
}
