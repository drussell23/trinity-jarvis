//  WhisperLogMel.swift
//  JARVISAudio
//
//  Smart Turn v3 is a Whisper-Tiny encoder with a classifier head, and its
//  reference inference (`pipecat-ai/smart-turn` inference.py at 4786657e) feeds
//  it `transformers.WhisperFeatureExtractor(chunk_length=8)` output computed on
//  the LAST 8 s of the turn, left-padded with zeros, `do_normalize=True`. This
//  is that extractor, step for step, so the model sees in Swift exactly what it
//  was trained on:
//
//    1. zero-mean / unit-variance normalisation (ε = 1e-7)
//    2. STFT, n_fft = 400, hop = 160, periodic Hann, centre-padded by reflection
//    3. power spectrum → 80 Slaney-scale, Slaney-normalised mel filters 0–8 kHz
//    4. log10(max(mel, 1e-10)), last frame dropped, floor at (max − 8),
//       then (x + 4) / 4
//
//  The geometry (n_fft, hop, mels, rate) is Whisper's and is fixed by the
//  model, not a tunable; the window LENGTH in seconds is read from the ONNX
//  model's input shape at load (`frames · hop / rate`), not assumed.
//  `JARVISAudioTests/WhisperLogMelTests` checks it against values computed by
//  transformers 4.57.6 on the same synthetic input.
//
//  The 400-point DFT is not a radix vDSP's FFT supports (400 = 25·16), so it is
//  a precomputed DFT matrix applied with one `vDSP_mmul` per transform — ~0.1 GFLOP
//  for 8 s, a few milliseconds on Apple silicon, allocated once.

import Accelerate
import Foundation

public final class WhisperLogMel: @unchecked Sendable {
    // @unchecked: immutable after init except the scratch buffers, and a
    // single instance is only ever driven from one actor.

    public let sampleRate: Double = 16_000
    public let nFFT = 400
    public let hop = 160
    public let nMels = 80
    public let frames: Int
    public var samples: Int { frames * hop }

    private let bins: Int
    private let cosT: [Float]   // nFFT × bins (DFT matrix, transposed for vDSP_mmul)
    private let sinT: [Float]
    private let melT: [Float]   // bins × nMels
    private let window: [Float]

    /// - Parameter frames: model input frames (800 for Smart Turn's 8 s).
    public init(frames: Int) {
        precondition(frames > 0)
        self.frames = frames
        bins = nFFT / 2 + 1
        let n = 400, b = n / 2 + 1, mels = 80
        var c = [Float](repeating: 0, count: b * n)
        var s = [Float](repeating: 0, count: b * n)
        for k in 0..<b {
            for i in 0..<n {
                let a = -2.0 * Double.pi * Double(k * i) / Double(n)
                c[i * b + k] = Float(cos(a))
                s[i * b + k] = Float(sin(a))
            }
        }
        cosT = c; sinT = s
        // Periodic Hann (`window_function(400, "hann")`, periodic).
        window = (0..<n).map { Float(0.5 - 0.5 * cos(2 * Double.pi * Double($0) / Double(n))) }
        let fb = Self.slaneyMelFilterBank(bins: b, mels: mels, sampleRate: 16_000, fMin: 0, fMax: 8_000)
        var t = [Float](repeating: 0, count: b * mels)
        for m in 0..<mels { for k in 0..<b { t[k * mels + m] = fb[m * b + k] } }
        melT = t
    }

    // Slaney mel scale.
    static func hzToMel(_ f: Double) -> Double {
        let minLogHz = 1000.0, minLogMel = 15.0, logstep = 27.0 / log(6.4)
        return f < minLogHz ? 3.0 * f / 200.0 : minLogMel + log(f / minLogHz) * logstep
    }

    static func melToHz(_ m: Double) -> Double {
        let minLogHz = 1000.0, minLogMel = 15.0, logstep = log(6.4) / 27.0
        return m < minLogMel ? 200.0 * m / 3.0 : minLogHz * exp(logstep * (m - minLogMel))
    }

    static func slaneyMelFilterBank(bins: Int, mels: Int, sampleRate: Double, fMin: Double, fMax: Double) -> [Float] {
        let mMin = hzToMel(fMin), mMax = hzToMel(fMax)
        let pts = (0..<(mels + 2)).map { melToHz(mMin + (mMax - mMin) * Double($0) / Double(mels + 1)) }
        let fft = (0..<bins).map { Double($0) * (sampleRate / 2) / Double(bins - 1) }
        var fb = [Float](repeating: 0, count: mels * bins)
        for m in 0..<mels {
            let lo = pts[m], mid = pts[m + 1], hi = pts[m + 2]
            let enorm = 2.0 / (hi - lo)
            for k in 0..<bins {
                let down = (fft[k] - lo) / (mid - lo)
                let up = (hi - fft[k]) / (hi - mid)
                let w = max(0, min(down, up))
                fb[m * bins + k] = Float(w * enorm)
            }
        }
        return fb
    }

    /// Features (nMels × frames, row-major) of the last `samples` of `audio`
    /// (16 kHz mono), left-padded with zeros when shorter.
    public func features(_ audio: [Float]) -> [Float] {
        let total = samples
        var x = [Float](repeating: 0, count: total)
        let take = min(audio.count, total)
        if take > 0 {
            x.withUnsafeMutableBufferPointer { dst in
                audio.withUnsafeBufferPointer { src in
                    (dst.baseAddress! + (total - take)).update(from: src.baseAddress! + (audio.count - take), count: take)
                }
            }
        }
        // 1. normalise
        var mean: Float = 0, meanSq: Float = 0
        vDSP_meanv(x, 1, &mean, vDSP_Length(total))
        vDSP_measqv(x, 1, &meanSq, vDSP_Length(total))
        let variance = max(0, meanSq - mean * mean)
        let scale = 1 / sqrtf(variance + 1e-7)
        var negMean = -mean
        var scl = scale
        vDSP_vsadd(x, 1, &negMean, &x, 1, vDSP_Length(total))
        vDSP_vsmul(x, 1, &scl, &x, 1, vDSP_Length(total))

        // 2. centre padding by reflection (numpy "reflect": edge sample not repeated)
        let pad = nFFT / 2
        var padded = [Float](repeating: 0, count: total + 2 * pad)
        for i in 0..<pad { padded[pad - 1 - i] = x[i + 1]; padded[pad + total + i] = x[total - 2 - i] }
        padded.withUnsafeMutableBufferPointer { p in x.withUnsafeBufferPointer { p.baseAddress!.advanced(by: pad).update(from: $0.baseAddress!, count: total) } }
        let nFrames = 1 + total / hop                 // 801 for 8 s; the last is dropped
        var framed = [Float](repeating: 0, count: nFrames * nFFT)
        for f in 0..<nFrames {
            padded.withUnsafeBufferPointer { src in
                framed.withUnsafeMutableBufferPointer { dst in
                    vDSP_vmul(src.baseAddress! + f * hop, 1, window, 1, dst.baseAddress! + f * nFFT, 1, vDSP_Length(nFFT))
                }
            }
        }
        // DFT: (nFrames × nFFT) · (nFFT × bins) → nFrames × bins, real and imaginary.
        var re = [Float](repeating: 0, count: nFrames * bins)
        var im = [Float](repeating: 0, count: nFrames * bins)
        vDSP_mmul(framed, 1, cosT, 1, &re, 1, vDSP_Length(nFrames), vDSP_Length(bins), vDSP_Length(nFFT))
        vDSP_mmul(framed, 1, sinT, 1, &im, 1, vDSP_Length(nFrames), vDSP_Length(bins), vDSP_Length(nFFT))
        var power = [Float](repeating: 0, count: nFrames * bins)
        vDSP_vmma(re, 1, re, 1, im, 1, im, 1, &power, 1, vDSP_Length(nFrames * bins))
        // 3. mel: (nFrames × bins) · (bins × nMels) → nFrames × nMels
        var mel = [Float](repeating: 0, count: nFrames * nMels)
        vDSP_mmul(power, 1, melT, 1, &mel, 1, vDSP_Length(nFrames), vDSP_Length(nMels), vDSP_Length(bins))
        // 4. log10, drop last frame, dynamic-range floor, scale
        var out = [Float](repeating: 0, count: nMels * frames)
        let used = min(frames, nFrames - 1)
        var peak = -Float.infinity
        for m in 0..<nMels {
            for t in 0..<used {
                let v = log10f(max(mel[t * nMels + m], 1e-10))
                out[m * frames + t] = v
                peak = max(peak, v)
            }
        }
        let floor = peak - 8
        for i in 0..<out.count { out[i] = (max(out[i], floor) + 4) / 4 }
        return out
    }
}
