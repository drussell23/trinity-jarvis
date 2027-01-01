//  EventSettings.swift
//  JARVISSight
//
//  The policy's vision_loop.events, as the kernel sends it: every number is
//  required, and one that is missing or unusable is named. No defaults.

import CoreFoundation
import Foundation

public struct EventSettings: Equatable, Sendable {
    public struct Burst: Equatable, Sendable {
        /// Frames without a change that end a burst.
        public let quietFrames: Int
        /// The longest a burst lasts while it goes on changing.
        public let maxMs: Double
        /// Two boxes are one when their union is empty for at most this much of itself.
        public let maxWaste: Double
    }

    public struct Regions: Equatable, Sendable {
        /// A box is a known region when they overlap at least this much of their union.
        public let matchOverlap: Double
        /// Regions remembered for a window, and pictures remembered for a region.
        public let maxRegions, maxHashes: Int
        /// A place this many levels (of 255) or less from what was told of it is the source's noise.
        public let noiseLevels: Int
    }

    public struct Cycle: Equatable, Sendable {
        public let horizonS: Double
        public let minRepeats: Int
    }

    public struct Periodic: Equatable, Sendable {
        /// The spread of the time between changes, as a part of their mean.
        public let maxSpread: Double
        /// How far one change may be off the beat, as a part of the mean.
        public let maxOffBeat: Double
        public let minEvents: Int
        public let resetAfterS, reportHz: Double
    }

    public struct Media: Equatable, Sendable {
        /// Of the window, and of the changes seen.
        public let minWindowFraction, minUnseenFraction: Double
        /// It becomes media at the first rate, and stays it down to the second.
        public let minFps, exitFps, sustainS, reportHz: Double
    }

    /// What one stream may have waiting for a slow reader.
    public struct Outbox: Equatable, Sendable {
        public let maxEvents, maxBytes: Int
    }

    /// The places whose content is held back (HiddenPlaces).
    public struct Hidden: Equatable, Sendable {
        /// How long one reading of them speaks for, and how long a picture waits for a newer one.
        public let maxAgeMs, answerMs: Double
    }

    public let outbox: Outbox
    public let hidden: Hidden
    public let burst: Burst, regions: Regions, cycle: Cycle, periodic: Periodic, media: Media

    public init(_ given: [String: Any]) throws {
        let outbox = try Part(given, "outbox")
        self.outbox = Outbox(maxEvents: try outbox.count("max_events"), maxBytes: try outbox.count("max_bytes"))
        let hidden = try Part(given, "hidden")
        self.hidden = Hidden(maxAgeMs: try hidden.amount("max_age_ms"), answerMs: try hidden.amount("answer_ms"))
        let burst = try Part(given, "burst"), regions = try Part(given, "regions"), cycle = try Part(given, "cycle")
        let periodic = try Part(given, "periodic"), media = try Part(given, "media")
        self.burst = Burst(quietFrames: try burst.count("quiet_frames"), maxMs: try burst.amount("max_ms"),
                           maxWaste: try burst.fraction("max_waste"))
        self.regions = Regions(matchOverlap: try regions.fraction("match_overlap"),
                               maxRegions: try regions.count("max_regions"), maxHashes: try regions.count("max_hashes"),
                               noiseLevels: try regions.count("noise_levels"))
        self.cycle = Cycle(horizonS: try cycle.amount("horizon_s"), minRepeats: try cycle.count("min_repeats"))
        self.periodic = Periodic(maxSpread: try periodic.fraction("max_spread"),
                                 maxOffBeat: try periodic.fraction("max_off_beat"),
                                 minEvents: try periodic.count("min_events"),
                                 resetAfterS: try periodic.amount("reset_after_s"),
                                 reportHz: try periodic.amount("report_hz"))
        self.media = Media(minWindowFraction: try media.fraction("min_window_fraction"),
                           minUnseenFraction: try media.fraction("min_unseen_fraction"),
                           minFps: try media.amount("min_fps"), exitFps: try media.amount("exit_fps"),
                           sustainS: try media.amount("sustain_s"), reportHz: try media.amount("report_hz"))
        guard self.media.exitFps <= self.media.minFps else { throw FieldRefused("media.exit_fps") }
    }
}

/// One named part of the settings.
private struct Part {
    let name: String, given: [String: Any]

    init(_ whole: [String: Any], _ name: String) throws {
        guard let part = whole[name] as? [String: Any] else { throw FieldRefused(name) }
        (self.name, given) = (name, part)
    }

    private func number(_ key: String, _ fits: (Double) -> Bool) throws -> Double {
        guard let n = given[key] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
              n.doubleValue.isFinite, fits(n.doubleValue) else { throw FieldRefused("\(name).\(key)") }
        return n.doubleValue
    }

    func amount(_ key: String) throws -> Double { try number(key) { $0 > 0 } }
    func fraction(_ key: String) throws -> Double { try number(key) { $0 > 0 && $0 < 1 } }
    func count(_ key: String) throws -> Int { Int(try number(key) { (1...Double(Int32.max)).contains($0) && $0 == $0.rounded() }) }
}
