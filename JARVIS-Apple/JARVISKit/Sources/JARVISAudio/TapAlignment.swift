//
//  TapAlignment.swift
//  JARVISAudio
//
//  How far the RAW tap's audio is from the PROCESSED tap's for the same
//  instant -- the voice-processing unit's own delay -- measured live, on the
//  user's own speech (Senses->O+V Step 1, item 3).
//
//  2026-11-28: the alignment the voice sample is cut with was configured as
//  0 ms for every device (no `probe-split-tap` record on the operator's Mac),
//  while the probe once measured -20.5 ms on the MacBook microphone and an
//  AirPods restart logged the raw tap trailing by 314 ms. A wrong alignment
//  cuts the voiceprint's sample from the wrong place: a third of a second of
//  the room instead of the speech.
//
//  * `GccPhat.estimate` -- the generalised cross-correlation with the phase
//    transform: whitening every frequency to unit magnitude makes the room's
//    reverberation and the voice's formants collapse to one sharp peak at the
//    delay. Its peak-to-sidelobe ratio (PSR) says how sure the peak is.
//  * `TapAlignmentLearner` -- an estimate counts only above the policy's PSR
//    bar; the alignment moves only when the policy's number of turns agree
//    within one capture quantum (the hardware's own granularity). A fit to
//    noise lands at a random lag and never agrees.
//  * `TapAlignmentStore` -- the learned value per ROUTE (input and output
//    device, transport, rates: the voice-processing unit is one duplex unit),
//    written whole and owner-only.
//
//  Nothing here runs in a capture callback: it reads the rings the callbacks
//  already fill, after a turn, off the audio path.

import Accelerate
import Foundation

public enum GccPhat {
    public struct Estimate: Equatable, Sendable {
        /// Samples `signal` lags `reference` by: signal[n] ≈ reference[n - lag].
        public var lag: Int
        /// Peak over the sidelobes, in their standard deviations.
        public var psr: Double
        /// The peak is at the search window's edge: the delay may lie beyond it.
        public var atEdge: Bool
    }

    /// The delay of `signal` behind `reference`, searched over |lag| <= `maxLag`
    /// samples. nil when either is silent or too short to say.
    public static func estimate(reference a: [Float], signal b: [Float], maxLag: Int) -> Estimate? {
        let span = max(a.count, b.count)
        // (No window -- maxLag 0 -- has no sidelobes: nil below.)
        guard min(a.count, b.count) > 2 * 2 else { return nil }
        var n = 1
        while n < span + maxLag + 1 { n <<= 1 }
        guard let fwd = vDSP_DFT_zop_CreateSetup(nil, vDSP_Length(n), .FORWARD),
              let inv = vDSP_DFT_zop_CreateSetup(nil, vDSP_Length(n), .INVERSE) else { return nil }
        defer { vDSP_DFT_DestroySetup(fwd); vDSP_DFT_DestroySetup(inv) }
        let zero = [Float](repeating: 0, count: n)
        func spectrum(_ x: [Float]) -> ([Float], [Float]) {
            var re = [Float](repeating: 0, count: n), im = [Float](repeating: 0, count: n)
            var padded = x; padded += [Float](repeating: 0, count: n - x.count)
            vDSP_DFT_Execute(fwd, padded, zero, &re, &im)
            return (re, im)
        }
        let (ar, ai) = spectrum(a), (br, bi) = spectrum(b)
        // conj(A) · B, whitened to unit magnitude (the phase transform).
        var cr = [Float](repeating: 0, count: n), ci = [Float](repeating: 0, count: n)
        var energy: Float = 0
        for k in 0..<n {
            let re = ar[k] * br[k] + ai[k] * bi[k]
            let im = ar[k] * bi[k] - ai[k] * br[k]
            let mag = (re * re + im * im).squareRoot()
            energy += mag
            if mag > 0 { cr[k] = re / mag; ci[k] = im / mag }
        }
        guard energy > 0 else { return nil }
        var rr = [Float](repeating: 0, count: n), ri = [Float](repeating: 0, count: n)
        vDSP_DFT_Execute(inv, cr, ci, &rr, &ri)
        // Lag k sits at index k (k >= 0) or n + k (k < 0).
        let lags = Array(-maxLag...maxLag)
        let values = lags.map { rr[($0 + n) % n] }
        guard let top = values.indices.max(by: { values[$0] < values[$1] }) else { return nil }
        // The sidelobes: the window without the peak's own lobe (its
        // neighbours, which a delay between two samples shares).
        let side = values.indices.filter { abs($0 - top) > 1 }.map { Double(values[$0]) }
        guard side.count > 1 else { return nil }
        let mean = side.reduce(0, +) / Double(side.count)
        let sd = (side.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / Double(side.count)).squareRoot()
        // Sidelobes all alike (the taps identical, as offline): the peak is all there is.
        let psr = sd > 0 ? (Double(values[top]) - mean) / sd : (Double(values[top]) > mean ? .infinity : 0)
        return Estimate(lag: lags[top], psr: psr,
                        atEdge: top == 0 || top == values.count - 1)
    }
}

/// What the tap alignment's learning is told by policy (`audio_frontend` ->
/// `JARVIS_AUDIOD_TAP_ALIGNMENT_*`).
public struct TapAlignmentPolicy: Sendable, Equatable {
    /// The PSR an estimate needs to count at all.
    public var minPsr: Double
    /// How many counted turns must agree before the alignment moves.
    public var agreeing: Int
    public init(minPsr: Double, agreeing: Int) { self.minPsr = minPsr; self.agreeing = max(1, agreeing) }
}

/// Where a route's alignment came from.
public enum TapAlignmentBasis: String, Sendable, Codable {
    case configured, probe, learned
}

/// The alignment learned on one route from turns that agree.
public struct TapAlignmentLearner: Sendable {
    public let policy: TapAlignmentPolicy
    /// How close two turns' alignments must be to agree (ms): one capture
    /// quantum, the delivery granularity the hardware itself imposes.
    public let toleranceMs: Double
    public private(set) var alignmentMs: Double
    public private(set) var basis: TapAlignmentBasis
    /// The latest counted turns' alignments (ms), oldest first.
    public private(set) var recent: [Double] = []
    public private(set) var refused = 0

    public init(policy: TapAlignmentPolicy, toleranceMs: Double, alignmentMs: Double, basis: TapAlignmentBasis) {
        self.policy = policy
        self.toleranceMs = toleranceMs
        self.alignmentMs = alignmentMs
        self.basis = basis
    }

    /// One turn's estimate of the RESIDUAL delay (raw behind processed, ms,
    /// beyond the alignment it was cut with). Returns the new alignment when
    /// it moved.
    public mutating func observe(_ e: GccPhat.Estimate, sampleRate: Double) -> Double? {
        // A peak at the search's edge (half the sample away) is no measurement:
        // the delay may lie beyond what the sample can show.
        guard !e.atEdge, e.psr >= policy.minPsr else { refused += 1; return nil }
        recent.append(alignmentMs + Double(e.lag) / sampleRate * 1000)
        if recent.count > policy.agreeing { recent.removeFirst(recent.count - policy.agreeing) }
        guard recent.count == policy.agreeing else { return nil }
        let sorted = recent.sorted()
        let median = sorted[sorted.count / 2]
        guard recent.allSatisfy({ abs($0 - median) <= toleranceMs }) else { return nil }
        guard basis != .learned || abs(median - alignmentMs) > toleranceMs / 2 else { return nil }
        alignmentMs = median
        basis = .learned
        recent.removeAll()
        return median
    }
}

/// The learned alignment of each route (`<runtime>/tap_alignment.json`,
/// schema `tap_alignment.1`), written whole to a private file then renamed
/// into place, owner-only. A file that cannot be read starts empty.
public enum TapAlignmentStore {
    public static let name = "tap_alignment.json"
    public static let schema = "tap_alignment.1"

    public struct Record: Codable, Equatable, Sendable {
        public var alignmentMs: Double
        public var turns: Int
        public var at: String
        enum CodingKeys: String, CodingKey { case alignmentMs = "raw_minus_processed_ms", turns, at }
    }

    struct File: Codable { var schema: String; var routes: [String: Record] }

    public static func url(_ directory: URL) -> URL { directory.appendingPathComponent(name) }

    public static func load(_ directory: URL) -> [String: Record] {
        guard let d = try? Data(contentsOf: url(directory)),
              let f = try? JSONDecoder().decode(File.self, from: d), f.schema == schema else { return [:] }
        return f.routes
    }

    public static func alignment(_ directory: URL, route: String) -> Double? {
        load(directory)[route].map(\.alignmentMs).flatMap { $0.isFinite ? $0 : nil }
    }

    /// Where a route's alignment starts: learned on it, else the operator's
    /// `probe-split-tap` for its input device, else configured.
    public static func starting(_ directory: URL, route: String, inputDevice: String,
                                configured: Double) -> (Double, TapAlignmentBasis) {
        alignment(directory, route: route).map { ($0, .learned) }
            ?? SplitTapLedger.latestAlignmentMs(directory: directory, device: inputDevice).map { ($0, .probe) }
            ?? (configured, .configured)
    }

    @discardableResult
    public static func save(_ directory: URL, route: String, alignmentMs: Double, turns: Int) -> Bool {
        var routes = load(directory)
        routes[route] = Record(alignmentMs: alignmentMs, turns: turns, at: ISO8601DateFormatter().string(from: Date()))
        guard let data = try? JSONEncoder().encode(File(schema: schema, routes: routes)) else { return false }
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: directory, withIntermediateDirectories: true,
                                   attributes: [.posixPermissions: 0o700])
            let tmp = directory.appendingPathComponent(".\(name).\(UUID().uuidString)")
            guard fm.createFile(atPath: tmp.path, contents: data, attributes: [.posixPermissions: 0o600]) else { return false }
            guard rename(tmp.path, url(directory).path) == 0 else { try? fm.removeItem(at: tmp); return false }
            return true
        } catch {
            return false
        }
    }
}
