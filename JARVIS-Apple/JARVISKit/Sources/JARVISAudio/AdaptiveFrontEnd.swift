//  AdaptiveFrontEnd.swift — when speech starts and continues, and how clean it was.
//
//  Two domains, kept apart:
//
//  * NEURAL (Silero speech probability). The bar a window must clear to START
//    a turn follows the probability the VAD gives the room when nobody is
//    speaking — sampled only on idle windows (no turn open, past the
//    post-turn hangover, JARVIS's own voice silent) — through an asymmetric
//    tracker that falls fast and rises slow: a loud burst (a TV, a fan) lifts
//    the bar a little at a time, and quiet brings it straight back, so JARVIS
//    is never left deaf. start = clamp(floor + margin, min, max); a turn
//    CONTINUES above a strictly lower bar (Schmitt hysteresis), so raising the
//    start bar for the room never chops a soft syllable inside a turn. Speech
//    whose energy stands far above the room's energy floor (near-field: the
//    user at the microphone) starts at the policy minimum whatever the room.
//
//  * ACOUSTIC (dBFS energy). The room's energy floor is the onset trace's own
//    (`OnsetTraceBack.noiseFloor`, nothing recomputed), through the same
//    asymmetric tracker. A turn's SNR is over its speech-active windows only
//    (pre-roll silence would lower it), and its opening `boundaryMs` window is
//    measured against the floor: energy already well above it at the very
//    first sample captured means the speech began before the capture did — a
//    clipped onset.
//
//  Per microphone (device UID and transport), only the QUIET baseline of each
//  domain is kept across restarts: a loud session yesterday never leaves the
//  bar raised in a quiet room today. Every bound is configuration
//  (`AudioDaemonConfig`, from the policy file through the backend).

import Foundation

/// Falls fast, rises slow: `rise` and `fall` are the fraction of the gap
/// closed per observation (0...1). nil until it has seen something.
public struct AsymmetricFloor: Sendable, Codable, Equatable {
    public private(set) var value: Double?

    public init(value: Double? = nil) { self.value = value }

    public mutating func observe(_ x: Double, rise: Double, fall: Double) {
        guard x.isFinite else { return }
        guard let v = value else { value = x; return }
        let k = x < v ? fall : rise
        value = v + (x - v) * min(1, max(0, k))
    }
}

/// The numbers a turn reports of its own audio (numeric only).
public struct TurnAcoustics: Sendable, Codable, Equatable {
    /// Mean energy of the turn's speech-active windows, dBFS.
    public var speechRmsDb: Double?
    /// The room's energy floor when the turn began, dBFS.
    public var ambientDb: Double?
    /// speechRmsDb − ambientDb.
    public var snrDb: Double?
    /// The opening window's energy over the floor, dB.
    public var boundarySnrDb: Double?
    /// The speech was already loud at the first captured sample.
    public var clippedOnset: Bool?
    /// The bars in force when it began.
    public var startThreshold: Double
    public var continueThreshold: Double
    /// The VAD's idle-room probability floor then (nil: not learned yet).
    public var speechFloor: Double?

    enum CodingKeys: String, CodingKey {
        case speechRmsDb = "speech_rms_db", ambientDb = "ambient_db", snrDb = "snr_db"
        case boundarySnrDb = "boundary_snr_db", clippedOnset = "clipped_onset"
        case startThreshold = "start_threshold", continueThreshold = "continue_threshold"
        case speechFloor = "speech_floor"
    }
}

/// What the room's energy floor may be (dBFS, mean square), from the policy's
/// `audio_frontend.noise_floor`. A room is not quieter than `minDbfs` nor
/// louder than `maxDbfs`; a reading under `digitalSilenceDbfs` is no room at
/// all (samples the capture never held, a muted device); and one turn moves
/// the floor at most `maxStepDbPerTurn`.
public struct NoiseFloorBounds: Sendable, Equatable {
    public var minDbfs: Double
    public var maxDbfs: Double
    public var digitalSilenceDbfs: Double
    public var maxStepDbPerTurn: Double

    public init(minDbfs: Double, maxDbfs: Double, digitalSilenceDbfs: Double, maxStepDbPerTurn: Double) {
        self.minDbfs = minDbfs; self.maxDbfs = maxDbfs
        self.digitalSilenceDbfs = digitalSilenceDbfs; self.maxStepDbPerTurn = maxStepDbPerTurn
    }

    /// `digitalSilenceDbfs` as a mean square (what a frame's energy is compared with).
    public var silenceMeanSquare: Float { Float(pow(10, digitalSilenceDbfs / 10)) }

    /// Whether a reading is a room's (finite, at or above digital silence).
    public func isRoom(_ db: Double) -> Bool { db.isFinite && db >= digitalSilenceDbfs }

    /// A floor inside the bounds; nil when it is no number.
    public func clamped(_ db: Double?) -> Double? {
        guard let db, db.isFinite else { return nil }
        return min(maxDbfs, max(minDbfs, db))
    }

    /// Where the floor stands after a turn that would take it from `from` to
    /// `to`: at most one step away, inside the bounds.
    public func stepped(from: Double, to: Double) -> Double {
        let step = min(maxStepDbPerTurn, max(-maxStepDbPerTurn, to - from))
        return min(maxDbfs, max(minDbfs, from + step))
    }
}

public struct FrontEndSettings: Sendable, Equatable {
    public var minStart: Double
    public var maxStart: Double
    public var margin: Double
    public var hysteresisGap: Double
    public var releaseMin: Double
    public var floorRise: Double
    public var floorFall: Double
    public var hangoverMs: Double
    public var breakthroughDb: Double
    public var boundaryMs: Double
    public var clipSnrDb: Double
    public var noiseFloor: NoiseFloorBounds

    public init(minStart: Double, maxStart: Double, margin: Double, hysteresisGap: Double, releaseMin: Double,
                floorRise: Double, floorFall: Double, hangoverMs: Double, breakthroughDb: Double,
                boundaryMs: Double, clipSnrDb: Double, noiseFloor: NoiseFloorBounds) {
        self.minStart = minStart; self.maxStart = maxStart; self.margin = margin
        self.hysteresisGap = hysteresisGap; self.releaseMin = releaseMin
        self.floorRise = floorRise; self.floorFall = floorFall; self.hangoverMs = hangoverMs
        self.breakthroughDb = breakthroughDb; self.boundaryMs = boundaryMs; self.clipSnrDb = clipSnrDb
        self.noiseFloor = noiseFloor
    }
}

/// Energy of samples as dBFS (mean square, floored at the smallest normal).
public func meanSquareDb(_ s: ArraySlice<Float>) -> Double {
    guard !s.isEmpty else { return -.infinity }
    var e: Double = 0
    for v in s { e += Double(v) * Double(v) }
    return 10 * log10(max(e / Double(s.count), Double(Float.leastNormalMagnitude)))
}

public struct AdaptiveFrontEnd: Sendable {
    public let settings: FrontEndSettings
    /// The VAD's idle-room probability floor (ephemeral: this session's room).
    public private(set) var speechFloor: AsymmetricFloor
    /// The room's energy floor, mean-square dBFS (ephemeral).
    public private(set) var energyFloorDb: AsymmetricFloor
    /// The quiet baselines this device keeps across restarts.
    public private(set) var baseline: DeviceBaseline
    /// The saved energy floor lay outside the bounds and was put at one: that
    /// is where it is HELD, not what this room measured. The first turn that
    /// holds sound is the room, whole (a step a turn from a bound that far
    /// off took the rest of the run to come back, 2026-12-27).
    private var floorIsABound: Bool

    public struct DeviceBaseline: Sendable, Codable, Equatable {
        public var speechFloor: Double?
        public var energyFloorDb: Double?
        public init(speechFloor: Double? = nil, energyFloorDb: Double? = nil) {
            self.speechFloor = speechFloor; self.energyFloorDb = energyFloorDb
        }
        enum CodingKeys: String, CodingKey { case speechFloor = "speech_floor", energyFloorDb = "energy_floor_db" }
    }

    public init(settings: FrontEndSettings, baseline: DeviceBaseline = .init()) {
        // A floor kept by an earlier build may be no room's (-150 dBFS, dragged
        // there by digital silence): read inside the bounds, like one observed.
        let kept = settings.noiseFloor.clamped(baseline.energyFloorDb)
        self.settings = settings
        self.baseline = DeviceBaseline(speechFloor: baseline.speechFloor, energyFloorDb: kept)
        speechFloor = AsymmetricFloor(value: baseline.speechFloor)
        energyFloorDb = AsymmetricFloor(value: kept)
        floorIsABound = kept != nil && kept != baseline.energyFloorDb
    }

    // MARK: thresholds

    /// The bar to START a turn on a window of `windowDb` energy (nil: unmeasured).
    public func startThreshold(windowDb: Double? = nil) -> Double {
        if let w = windowDb, let f = energyFloorDb.value, w - f >= settings.breakthroughDb {
            return settings.minStart                       // near-field: the user at the microphone
        }
        return roomStart
    }

    /// The room's start bar, before any near-field breakthrough.
    public var roomStart: Double {
        let raw = (speechFloor.value ?? 0) + settings.margin
        return min(settings.maxStart, max(settings.minStart, raw))
    }

    /// The strictly lower bar a turn CONTINUES above.
    public var continueThreshold: Double {
        min(roomStart, max(settings.releaseMin, roomStart - settings.hysteresisGap))
    }

    // MARK: learning (idle windows only — the caller decides idle)

    /// One idle window's VAD probability. Returns true when the quiet
    /// baseline changed (the caller persists it).
    public mutating func observeIdle(probability p: Double) -> Bool {
        speechFloor.observe(p, rise: settings.floorRise, fall: settings.floorFall)
        return refreshBaseline()
    }

    /// The onset trace's noise floor (mean square, linear), once a turn.
    /// Digital silence is not a room and teaches nothing; a room's reading is
    /// taken inside the bounds, and moves the floor at most one step.
    public mutating func observeNoiseFloor(meanSquare: Float) -> Bool {
        guard meanSquare > 0 else { return false }
        let bounds = settings.noiseFloor
        let db = 10 * log10(Double(meanSquare))
        guard bounds.isRoom(db), let heard = bounds.clamped(db) else { return false }
        if let from = energyFloorDb.value, !floorIsABound {
            var tracked = energyFloorDb
            tracked.observe(heard, rise: settings.floorRise, fall: settings.floorFall)
            energyFloorDb = AsymmetricFloor(value: bounds.stepped(from: from, to: tracked.value ?? heard))
        } else {
            energyFloorDb = AsymmetricFloor(value: heard)
            floorIsABound = false
        }
        return refreshBaseline()
    }

    /// The baseline is the floor only while the room is QUIET — its start bar
    /// at the policy minimum: an elevated room is this session's, never kept.
    private mutating func refreshBaseline() -> Bool {
        guard roomStart <= settings.minStart else { return false }
        let next = DeviceBaseline(speechFloor: speechFloor.value, energyFloorDb: energyFloorDb.value)
        guard next != baseline else { return false }
        baseline = next
        return true
    }

    // MARK: a turn's own audio

    /// The numbers of one turn: `speechWindowsDb` its speech-active windows'
    /// energies (dBFS), `opening` its first captured samples, `ambientDb` the
    /// room's energy floor it is measured against (the onset trace's, read
    /// before the speech: a span with no rise above it reports no floor).
    public func acoustics(speechWindowsDb: [Double], opening: ArraySlice<Float>, ambientDb: Double?,
                          startThreshold start: Double, continueThreshold cont: Double) -> TurnAcoustics {
        let finite = speechWindowsDb.filter(\.isFinite)
        let speech: Double? = finite.isEmpty ? nil
            : 10 * log10(finite.reduce(0) { $0 + pow(10, $1 / 10) } / Double(finite.count))
        let floor = ambientDb
        let boundary: Double? = opening.isEmpty || floor == nil ? nil : meanSquareDb(opening) - floor!
        return TurnAcoustics(speechRmsDb: speech, ambientDb: floor,
                             snrDb: speech.flatMap { s in floor.map { s - $0 } },
                             boundarySnrDb: boundary, clippedOnset: boundary.map { $0 >= settings.clipSnrDb },
                             startThreshold: start, continueThreshold: cont, speechFloor: speechFloor.value)
    }
}

// MARK: - The quiet baselines, per microphone

/// `<runtime>/frontend_baselines.json`: device key → its quiet baseline.
/// Written atomically, owner-only. A file that cannot be read starts empty.
public enum FrontEndBaselineStore {
    public static func url(_ directory: URL) -> URL { directory.appendingPathComponent("frontend_baselines.json") }

    public static func key(uid: String, transport: String) -> String { "\(uid)|\(transport)" }

    public static func load(_ directory: URL) -> [String: AdaptiveFrontEnd.DeviceBaseline] {
        guard let d = try? Data(contentsOf: url(directory)),
              let all = try? JSONDecoder().decode([String: AdaptiveFrontEnd.DeviceBaseline].self, from: d) else { return [:] }
        return all
    }

    @discardableResult
    public static func save(_ baseline: AdaptiveFrontEnd.DeviceBaseline, key: String, directory: URL) -> Bool {
        var all = load(directory)
        all[key] = baseline
        guard let data = try? JSONEncoder().encode(all) else { return false }
        let tmp = directory.appendingPathComponent(".frontend_baselines.\(UUID().uuidString)")
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            guard FileManager.default.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600])
            else { return false }
            _ = try FileManager.default.replaceItemAt(url(directory), withItemAt: tmp)
            return true
        } catch {
            try? FileManager.default.removeItem(at: tmp)
            return false
        }
    }
}
