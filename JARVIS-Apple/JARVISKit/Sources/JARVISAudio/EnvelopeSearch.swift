//
//  EnvelopeSearch.swift
//  JARVISAudio
//
//  Where a turn's speech is in the raw feed, however far off: the loudness
//  curve of the processed audio slid over the raw feed's, by FFT.
//
//  2026-12-31: `GccPhat` was searched half a sample each way, so a raw feed
//  three seconds behind could never be found again. A loudness curve is a few
//  thousand points for ten seconds of sound, so the whole ring's neighbourhood
//  is searched at once; `GccPhat` then finds the exact sample inside one hop.
//
//  Runs off the actor and off the audio path.

import Accelerate
import Foundation

public enum EnvelopeSearch {
    public struct Match: Equatable, Sendable {
        /// Where the reference's first level sits in the signal (hops).
        public var offset: Int
        /// The best place against the others, in their standard deviations.
        public var psr: Double
    }

    /// The loudness of each `hop` samples of `x`, dB; digital silence at `floorDb`.
    public static func levels(_ x: [Float], hop: Int, floorDb: Float = -160) -> [Float] {
        guard hop > 0 else { return [] }
        return x.withUnsafeBufferPointer { p in
            (0..<x.count / hop).map { i in
                var power: Float = 0
                vDSP_measqv(p.baseAddress! + i * hop, 1, &power, vDSP_Length(hop))
                return max(floorDb, 10 * log10(power))
            }
        }
    }

    /// The place in `signal` whose levels rise and fall as `reference`'s do.
    /// nil when either says nothing (flat, or no room to slide).
    public static func find(_ reference: [Float], in signal: [Float]) -> Match? {
        guard let shape = unit(reference), let r = likeness(shape, signal),
              let top = r.indices.max(by: { r[$0] < r[$1] }), r[top] > 0 else { return nil }
        return sharpness(r, top: top).map { Match(offset: top, psr: $0) }
    }

    /// `x` less its mean, at length one; nil when it is flat.
    static func unit(_ x: [Float]) -> [Float]? {
        let centred = vDSP.add(-vDSP.mean(x), x)
        let norm = vDSP.sumOfSquares(centred).squareRoot()
        return norm > 0 ? vDSP.divide(centred, norm) : nil
    }

    /// Pearson's r of `shape` (a `unit`) with every same-length part of `signal`, by FFT.
    static func likeness(_ shape: [Float], _ signal: [Float]) -> [Float]? {
        guard let dft = Spectrum(Spectrum.length(signal.count + shape.count)) else { return nil }
        let (re, im) = dft.product(shape, signal)
        let products = vDSP.divide(dft.inverse(re, im), Float(dft.n))
        return zip(products, lengths(signal, shape.count)).map { $1 > 0 ? $0 / $1 : 0 }
    }

    /// The length of each part of `x` (`m` long) less its own mean; zero for a flat one.
    private static func lengths(_ x: [Float], _ m: Int) -> [Float] {
        var sum = 0.0, squares = 0.0, out: [Double] = []
        for i in x.indices {
            let v = Double(x[i])
            sum += v; squares += v * v
            if i >= m { let gone = Double(x[i - m]); sum -= gone; squares -= gone * gone }
            if i >= m - 1 { out.append(squares - sum * sum / Double(m)) }
        }
        // What rounding leaves of a flat part is not a shape.
        return out.map { $0 > squares * 1e-12 ? Float($0.squareRoot()) : 0 }
    }

    /// How far the peak stands above everything outside its own lobe (the
    /// places around it still at half its height).
    static func sharpness(_ v: [Float], top: Int) -> Double? {
        let half = v[top] / 2
        var lo = top, hi = top
        while lo > 0, v[lo - 1] > half { lo -= 1 }
        while hi < v.count - 1, v[hi + 1] > half { hi += 1 }
        let side = (v[..<lo] + v[(hi + 1)...]).map(Double.init)
        return prominence(of: Double(v[top]), over: side)
    }
}

/// A complex DFT of one power-of-two length, both ways. One place for the setups.
final class Spectrum {
    let n: Int
    private let fwd: vDSP_DFT_Setup, inv: vDSP_DFT_Setup

    /// The power of two that holds `count`.
    static func length(_ count: Int) -> Int { var n = 1; while n < count { n <<= 1 }; return n }

    init?(_ n: Int) {
        guard let f = vDSP_DFT_zop_CreateSetup(nil, vDSP_Length(n), .FORWARD) else { return nil }
        guard let i = vDSP_DFT_zop_CreateSetup(nil, vDSP_Length(n), .INVERSE) else { vDSP_DFT_DestroySetup(f); return nil }
        self.n = n; fwd = f; inv = i
    }
    deinit { vDSP_DFT_DestroySetup(fwd); vDSP_DFT_DestroySetup(inv) }

    /// `x`, zeros after it to `n`.
    func forward(_ x: [Float]) -> ([Float], [Float]) {
        let zero = [Float](repeating: 0, count: n)
        var re = zero, im = zero
        vDSP_DFT_Execute(fwd, x + zero.prefix(n - x.count), zero, &re, &im)
        return (re, im)
    }

    /// The spectrum of `x` correlated with `y`: conj(X) · Y.
    func product(_ x: [Float], _ y: [Float]) -> ([Float], [Float]) {
        let (ar, ai) = forward(x), (br, bi) = forward(y)
        var re = [Float](repeating: 0, count: n), im = re
        for k in 0..<n {
            re[k] = ar[k] * br[k] + ai[k] * bi[k]
            im[k] = ar[k] * bi[k] - ai[k] * br[k]
        }
        return (re, im)
    }

    /// The real part, not divided by `n`.
    func inverse(_ re: [Float], _ im: [Float]) -> [Float] {
        var out = [Float](repeating: 0, count: n), rest = out
        vDSP_DFT_Execute(inv, re, im, &out, &rest)
        return out
    }
}
