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
//  * `RawFeedSearch` -- the whole search: the loudness curve finds the place
//    (`EnvelopeSearch`), `GccPhat` the exact sample.
//
//  What the delay means, and when it is a fault: `RawFeed.swift`. It is never
//  written to disk (2026-12-31: a saved 3 s made the next runs cut the room).
//
//  Nothing here runs in a capture callback: it reads the rings the callbacks
//  already fill, after a turn, off the audio path.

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
        // (No window -- maxLag 0 -- has no sidelobes: nil below.)
        guard let r = whitened(a, b, Spectrum.length(max(a.count, b.count) + maxLag)) else { return nil }
        // Lag k sits at index k (k >= 0) or n + k (k < 0).
        let lags = Array(-maxLag...maxLag)
        let values = lags.map { r[($0 + r.count) % r.count] }
        guard let top = values.indices.max(by: { values[$0] < values[$1] }) else { return nil }
        // The sidelobes: the window without the peak's own lobe (its
        // neighbours, which a delay between two samples shares).
        let side = values.indices.filter { abs($0 - top) > 1 }.map { Double(values[$0]) }
        // Sidelobes all alike (the taps identical, as offline): infinitely sure.
        guard let psr = prominence(of: Double(values[top]), over: side) else { return nil }
        return Estimate(lag: lags[top], psr: psr,
                        atEdge: top == 0 || top == values.count - 1)
    }

    /// conj(A) · B, every frequency at unit magnitude (the phase transform),
    /// back in time; nil when the two share nothing.
    private static func whitened(_ a: [Float], _ b: [Float], _ n: Int) -> [Float]? {
        guard let dft = Spectrum(n) else { return nil }
        var (re, im) = dft.product(a, b)
        var energy: Float = 0
        for k in 0..<n {
            let mag = (re[k] * re[k] + im[k] * im[k]).squareRoot()
            energy += mag
            if mag > 0 { re[k] /= mag; im[k] /= mag }
        }
        return energy > 0 ? dft.inverse(re, im) : nil
    }
}

/// How far `peak` stands above the `side` values, in their standard
/// deviations; nil for fewer than two.
func prominence(of peak: Double, over side: [Double]) -> Double? {
    guard side.count > 1 else { return nil }
    let mean = side.reduce(0, +) / Double(side.count)
    return (peak - mean) / (side.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / Double(side.count)).squareRoot()
}

/// Where a turn's speech is in a stretch of the raw feed.
public struct RawFeedSearch: Sendable {
    /// The turn as the processed tap heard it, at the models' rate.
    public var reference: [Float]
    /// The raw feed's stretch, at its own rate.
    public var signal: [Float]
    public var signalRate: Double
    public var modelRate: Double
    public var hopMs: Double
    /// The bars of the loudness search and of the sample search.
    public var minCorrPsr: Double
    public var minPsr: Double

    /// `frame`: where the reference's first sample is, in the signal's own frames.
    public struct Found: Equatable, Sendable { public var frame: Double; public var psr: Double }

    /// nil: not found, or not surely enough by either search.
    public func run() -> Found? {
        let hop = Int((hopMs / 1000 * modelRate).rounded()), wide = Int((hopMs / 1000 * signalRate).rounded())
        guard min(hop, wide) > 0,
              let place = EnvelopeSearch.find(EnvelopeSearch.levels(reference, hop: hop),
                                              in: EnvelopeSearch.levels(signal, hop: wide)),
              place.psr >= minCorrPsr else { return nil }
        let from = place.offset * wide
        let until = min(signal.count, from + Int((Double(reference.count) / modelRate * signalRate).rounded()))
        let cut = Resampler.convert(Array(signal[from..<until]), from: signalRate, to: modelRate)
        // The curve is right to about a hop; four of them each way hold the exact sample.
        guard let e = GccPhat.estimate(reference: reference, signal: cut, maxLag: hop * 4),
              !e.atEdge, e.psr >= minPsr else { return nil }
        return Found(frame: Double(from) + Double(e.lag) / modelRate * signalRate, psr: e.psr)
    }
}
