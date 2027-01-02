//  RegionHistory.swift
//  JARVISSight
//
//  What a changing place is, learned from how it changes: a caret, a clock, a
//  video, or something to read. No app is named and no size is in pixels.
//
//  It is given the exact hash of a place's pixels, never the pixels. Only an
//  exact hash can say "unchanged" or "seen before". A place whose content is
//  held back has no hash, and nothing of it is kept.

public enum RegionKind: Equatable, Sendable {
    case content
    case unchanged
    /// Pictures it has shown before, again and again.
    case cyclic
    /// Changes on a steady beat. *report*: it is time to say so again.
    case periodic(report: Bool)
    case media(report: Bool)
    case withheld
}

public struct RegionLook: Sendable {
    public let box: Box
    /// Nil: its content is held back.
    public let hash: UInt64?
    public let atNs: UInt64
    /// Accessibility said something inside it changed.
    public let spoken: Bool
    /// It holds what is being typed into, and that changed.
    public let typed: Bool

    public init(box: Box, hash: UInt64?, atNs: UInt64, spoken: Bool = false, typed: Bool = false) {
        (self.box, self.hash, self.atNs, self.spoken, self.typed) = (box, hash, atNs, spoken, typed)
    }
}

/// The mean and spread of the time between changes (Welford): fixed memory.
struct Beat {
    private(set) var count = 0
    private(set) var mean = 0.0
    private var squares = 0.0

    mutating func add(_ value: Double) {
        count += 1
        let away = value - mean
        mean += away / Double(count)
        squares += away * (value - mean)
    }

    /// The standard deviation, as a part of the mean.
    var spread: Double { count > 0 && mean > 0 ? (squares / Double(count)).squareRoot() / mean : .infinity }

    func fits(_ value: Double, _ off: Double) -> Bool { abs(value - mean) <= off * mean }
}

private func seconds(_ from: UInt64, _ to: UInt64) -> Double { to > from ? Double(to - from) / 1e9 : 0 }

struct Region {
    var box: Box
    private(set) var lastNs: UInt64
    private var last: UInt64?
    private var seen: [UInt64: UInt64] = [:]                 // a picture's hash -> when it was last shown
    private var returns = 0
    private var beat = Beat()
    private var recent: [(atNs: UInt64, unseen: Bool)] = []
    private var beganNs: UInt64
    private var isMedia = false
    private var reportedNs: UInt64?

    init(_ look: RegionLook) { (box, lastNs, beganNs) = (look.box, look.atNs, look.atNs) }

    var playing: Bool { isMedia }

    mutating func took(_ look: RegionLook, windowArea: Double, _ s: EventSettings) -> RegionKind {
        guard let hash = look.hash else { self = Region(look); return .withheld }
        guard hash != last else { return .unchanged }
        let known = seen[hash].map { seconds($0, look.atNs) <= s.cycle.horizonS } ?? false
        let first = last == nil, gap = seconds(lastNs, look.atNs)
        remember(hash, look.atNs, s.regions.maxHashes)
        (box, last, lastNs) = (look.box, hash, look.atNs)
        returns = known ? returns + 1 : 0
        if look.typed { (beat, isMedia, recent, returns) = (Beat(), false, [], 0); return .content }
        let media = plays(look, unseen: !known, windowArea: windowArea, s.media)
        let steady = keepsTime(gap, first: first, s)
        if media { return .media(report: due(look.atNs, s.media.reportHz)) }
        if returns >= s.cycle.minRepeats { return .cyclic }
        if steady && !look.spoken { return .periodic(report: due(look.atNs, s.periodic.reportHz)) }
        reportedNs = nil
        return .content
    }

    private mutating func remember(_ hash: UInt64, _ atNs: UInt64, _ most: Int) {
        seen[hash] = atNs
        if seen.count > most, let oldest = seen.min(by: { $0.value < $1.value })?.key { seen[oldest] = nil }
    }

    private mutating func due(_ atNs: UInt64, _ hz: Double) -> Bool {
        if let reported = reportedNs, seconds(reported, atNs) < 1 / hz { return false }
        reportedNs = atNs
        return true
    }

    /// Whether the change came on the beat it has kept so far. One that is off it starts the beat again.
    /// A beat as fast as a video's is no clock: smooth scrolling keeps perfect time.
    private mutating func keepsTime(_ gap: Double, first: Bool, _ settings: EventSettings) -> Bool {
        let s = settings.periodic
        guard !first, gap * settings.media.exitFps > 1 else { beat = Beat(); return false }
        let kept = beat.count >= s.minEvents
        if gap > s.resetAfterS || (kept && !beat.fits(gap, s.maxOffBeat)) { beat = Beat(); return false }
        beat.add(gap)
        if beat.count >= s.minEvents && beat.spread > s.maxSpread { beat = Beat(); return false }
        return kept
    }

    private mutating func plays(_ look: RegionLook, unseen: Bool, windowArea: Double, _ s: EventSettings.Media) -> Bool {
        recent.append((look.atNs, unseen))
        recent.removeAll { seconds($0.atNs, look.atNs) >= s.sustainS }
        if recent.count == 1 || look.spoken { beganNs = look.atNs }
        let rate = Double(recent.count) / s.sustainS, needed = isMedia ? s.exitFps : s.minFps
        let large = windowArea > 0 && look.box.area >= s.minWindowFraction * windowArea
        let mostlyNew = Double(recent.count(where: \.unseen)) >= s.minUnseenFraction * Double(recent.count)
        let lasted = isMedia || seconds(beganNs, look.atNs) >= s.sustainS
        let plays = !look.spoken && large && mostlyNew && lasted && rate >= needed
        if plays != isMedia { reportedNs = nil }
        isMedia = plays
        return plays
    }
}

/// The changing places of one window.
public struct RegionHistory {
    private let settings: EventSettings
    private var regions: [Region] = []

    public init(_ settings: EventSettings) { self.settings = settings }

    public var count: Int { regions.count }

    /// The places a video plays in: their boxes are taken out before a burst is told.
    public var playing: [Box] { regions.filter(\.playing).map(\.box) }

    public mutating func took(_ look: RegionLook, windowArea: Double) -> RegionKind {
        let best = regions.indices.max { regions[$0].box.overlap(look.box) < regions[$1].box.overlap(look.box) }
        var region: Region
        if let best, regions[best].box.overlap(look.box) >= settings.regions.matchOverlap {
            region = regions.remove(at: best)
        } else {
            region = Region(look)
        }
        let kind = region.took(look, windowArea: windowArea, settings)
        regions.append(region)                               // the latest last: the oldest is let go first
        if regions.count > settings.regions.maxRegions { regions.removeFirst() }
        return kind
    }

    /// The window changed its size, or no one may look: every place is learned again.
    public mutating func forget() { regions = [] }

    /// What is learned of a place something came up over (the focus, a dialog, a sheet).
    public mutating func forget(under box: Box) { regions.removeAll { $0.box.shared(box) > 0 } }
}
