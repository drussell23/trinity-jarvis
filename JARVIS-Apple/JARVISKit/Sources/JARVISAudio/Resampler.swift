//  Resampler.swift
//  JARVISAudio
//
//  Float32 mono rate conversion off the render thread, via AVAudioConverter
//  (polyphase, anti-aliased — plain decimation folds everything above the new
//  Nyquist into the band a voiceprint is computed from).

@preconcurrency import AVFoundation
import Foundation

public final class Resampler: @unchecked Sendable {
    // @unchecked: one owner drives it serially (the ears' actor).
    public let fromRate: Double
    public let toRate: Double
    private let converter: AVAudioConverter?
    private let inFormat: AVAudioFormat
    private let outFormat: AVAudioFormat

    public init?(from: Double, to: Double) {
        guard from > 0, to > 0,
              let i = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: from, channels: 1, interleaved: false),
              let o = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: to, channels: 1, interleaved: false) else { return nil }
        fromRate = from; toRate = to; inFormat = i; outFormat = o
        if from == to { converter = nil } else {
            guard let c = AVAudioConverter(from: i, to: o) else { return nil }
            c.sampleRateConverterQuality = AVAudioQuality.high.rawValue
            converter = c
        }
    }

    /// Convert the next chunk of a continuous stream.
    public func process(_ samples: [Float]) -> [Float] {
        guard let converter else { return samples }
        guard !samples.isEmpty,
              let inBuf = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: AVAudioFrameCount(samples.count)) else { return [] }
        inBuf.frameLength = AVAudioFrameCount(samples.count)
        samples.withUnsafeBufferPointer { inBuf.floatChannelData![0].update(from: $0.baseAddress!, count: samples.count) }
        let cap = AVAudioFrameCount(Double(samples.count) * toRate / fromRate + 64)
        guard let outBuf = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return [] }
        let fed = FedFlag()
        var err: NSError?
        converter.convert(to: outBuf, error: &err) { _, status in
            if fed.value { status.pointee = .noDataNow; return nil }
            fed.value = true
            status.pointee = .haveData
            return inBuf
        }
        guard err == nil else { return [] }
        return Array(UnsafeBufferPointer(start: outBuf.floatChannelData![0], count: Int(outBuf.frameLength)))
    }

    /// Restart the stream (after a gap: the filter's history is no longer contiguous).
    public func reset() { converter?.reset() }

    /// One-shot conversion of a complete segment (flushes the filter tail).
    public static func convert(_ samples: [Float], from: Double, to: Double) -> [Float] {
        guard from != to, !samples.isEmpty, let r = Resampler(from: from, to: to) else { return samples }
        var out = r.process(samples)
        let want = Int((Double(samples.count) * to / from).rounded())
        if out.count < want { out += r.process([Float](repeating: 0, count: Int(from / to * 64) + 64)) }
        return Array(out.prefix(want))
    }

    private final class FedFlag: @unchecked Sendable { var value = false }
}
