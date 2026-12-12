//  EchoContamination.swift
//  JARVISAudio
//
//  How much of a RAW microphone segment is Daniel.
//
//  WHY THIS EXISTS INSTEAD OF A LOWER THRESHOLD
//  --------------------------------------------
//  While JARVIS speaks, the raw tap (which the voiceprint needs unprocessed)
//  hears the user AND Daniel coming back out of the speakers. Lowering the
//  voiceprint's bar during playback would accept a recording at a lower bar —
//  it treats the symptom (lower scores) by weakening the check. The cause is
//  physical and measurable: the daemon rendered Daniel itself, so it holds the
//  exact reference signal r. The raw signal is x = h∗r + s + n (echo path h,
//  user s, noise n). The share of x's power that is LINEARLY PREDICTABLE from r
//  is the echo's share — whatever h is — and that is the magnitude-squared
//  coherence weighted by x's spectrum:
//
//      γ²(f) = |Sxr(f)|² / (Sxx(f)·Srr(f))
//      contamination = Σ_f γ²(f)·Sxx(f) / Σ_f Sxx(f)       ("coherent output power")
//
//  estimated by Welch averaging over K Hann-windowed half-overlapping blocks.
//  A finite-K estimate of γ² is biased upward by ~1/K even for independent
//  signals, so each bin is bias-corrected: (γ² − 1/K)/(1 − 1/K), floored at 0.
//  The block length is derived from the longest echo path the room can have
//  (`echoMaxDelayMs`): a delay of D needs blocks well over D long or the
//  cross-spectrum decorrelates within a block — L = nextpow2(4·D).
//
//  The Python gate treats a contaminated segment as UNCERTAIN ("say it again",
//  asked once playback stops). The daemon only measures; it decides nothing.

import Accelerate
import Foundation

public struct EchoContamination: Sendable, Equatable, Codable {
    /// Coherent-power fraction, 0…1. 0 when Daniel was silent for the segment.
    public var coherentFraction: Double
    /// 10·log10(reference energy / raw energy). −∞ is reported as nil.
    public var referenceToRawDb: Double?
    /// How long Daniel was audibly playing during the segment.
    public var overlapMs: Double
    /// Welch blocks the estimate averaged (its confidence).
    public var blocks: Int
    /// Why the estimate is what it is: `measured`, `no_reference`, `too_short`.
    public var basis: String

    public static func none(overlapMs: Double = 0) -> EchoContamination {
        EchoContamination(coherentFraction: 0, referenceToRawDb: nil, overlapMs: overlapMs,
                          blocks: 0, basis: "no_reference")
    }

    enum CodingKeys: String, CodingKey {
        case coherentFraction = "coherent_fraction"
        case referenceToRawDb = "reference_to_raw_db"
        case overlapMs = "overlap_ms"
        case blocks, basis
    }
}

public enum EchoContaminationEstimator {

    /// Block length for a maximum echo path, at `sampleRate`.
    public static func blockLength(maxDelayMs: Double, sampleRate: Double) -> Int {
        let d = max(1.0, maxDelayMs / 1000 * sampleRate)
        var l = 64
        while Double(l) < 4 * d { l <<= 1 }
        return l
    }

    /// - Parameters:
    ///   - raw: the raw microphone segment.
    ///   - reference: Daniel's rendered signal over the SAME host-time span,
    ///     resampled to `raw`'s rate (zeros where nothing played).
    ///   - overlapMs: playback overlap reported with the result.
    public static func estimate(raw: [Float], reference: [Float], sampleRate: Double,
                                maxDelayMs: Double, overlapMs: Double) -> EchoContamination {
        let n = min(raw.count, reference.count)
        var refEnergy: Float = 0
        var rawEnergy: Float = 0
        if n > 0 {
            vDSP_svesq(reference, 1, &refEnergy, vDSP_Length(n))
            vDSP_svesq(raw, 1, &rawEnergy, vDSP_Length(n))
        }
        guard refEnergy > 0 else { return .none(overlapMs: overlapMs) }
        let ratioDb: Double? = rawEnergy > 0 ? 10 * log10(Double(refEnergy) / Double(rawEnergy)) : nil
        let l = blockLength(maxDelayMs: maxDelayMs, sampleRate: sampleRate)
        let hop = l / 2
        let k = n >= l ? (n - l) / hop + 1 : 0
        guard k >= 2, let dft = vDSP_DFT_zop_CreateSetup(nil, vDSP_Length(l), .FORWARD) else {
            return EchoContamination(coherentFraction: 0, referenceToRawDb: ratioDb, overlapMs: overlapMs,
                                     blocks: k, basis: "too_short")
        }
        defer { vDSP_DFT_DestroySetup(dft) }

        let bins = l / 2
        var window = [Float](repeating: 0, count: l)
        vDSP_hann_window(&window, vDSP_Length(l), Int32(vDSP_HANN_NORM))
        var sxx = [Double](repeating: 0, count: bins)
        var srr = [Double](repeating: 0, count: bins)
        var sxrRe = [Double](repeating: 0, count: bins)
        var sxrIm = [Double](repeating: 0, count: bins)
        var xr = [Float](repeating: 0, count: l), xi = [Float](repeating: 0, count: l)
        var rr = [Float](repeating: 0, count: l), ri = [Float](repeating: 0, count: l)
        let zero = [Float](repeating: 0, count: l)
        var xin = [Float](repeating: 0, count: l), rin = [Float](repeating: 0, count: l)

        for b in 0..<k {
            let off = b * hop
            raw.withUnsafeBufferPointer { vDSP_vmul($0.baseAddress! + off, 1, window, 1, &xin, 1, vDSP_Length(l)) }
            reference.withUnsafeBufferPointer { vDSP_vmul($0.baseAddress! + off, 1, window, 1, &rin, 1, vDSP_Length(l)) }
            vDSP_DFT_Execute(dft, xin, zero, &xr, &xi)
            vDSP_DFT_Execute(dft, rin, zero, &rr, &ri)
            for f in 1..<bins {                    // DC carries no echo information
                let a = Double(xr[f]), bI = Double(xi[f]), c = Double(rr[f]), d = Double(ri[f])
                sxx[f] += a * a + bI * bI
                srr[f] += c * c + d * d
                // X · conj(R)
                sxrRe[f] += a * c + bI * d
                sxrIm[f] += bI * c - a * d
            }
        }
        let invK = 1.0 / Double(k)
        var num = 0.0, den = 0.0
        for f in 1..<bins where sxx[f] > 0 {
            den += sxx[f]
            guard srr[f] > 0 else { continue }
            let g2 = (sxrRe[f] * sxrRe[f] + sxrIm[f] * sxrIm[f]) / (sxx[f] * srr[f])
            let corrected = max(0, (min(1, g2) - invK) / (1 - invK))
            num += corrected * sxx[f]
        }
        let frac = den > 0 ? min(1, num / den) : 0
        return EchoContamination(coherentFraction: frac, referenceToRawDb: ratioDb,
                                 overlapMs: overlapMs, blocks: k, basis: "measured")
    }
}
