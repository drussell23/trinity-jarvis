//  The signal-processing pieces, on synthetic signals with known answers.

import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

/// Deterministic pseudo-noise (xorshift), so every run sees the same signal.
/// Seeds are mixed (splitmix) so nearby seeds give unrelated streams.
struct Noise {
    var s: UInt64
    init(_ seed: UInt64) {
        var z = seed &+ 0x9E37_79B9_7F4A_7C15
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        s = (z ^ (z >> 31)) | 1
    }
    mutating func next() -> Float {
        s ^= s << 13; s ^= s >> 7; s ^= s << 17
        return Float(Double(s % 2_000_001) / 1_000_000 - 1)
    }
    mutating func block(_ n: Int, _ a: Float = 1) -> [Float] { (0..<n).map { _ in a * next() } }
}

extension OneAtATime {
@Suite struct CaptureRingTests {
    @Test func wrapsAndReadsBack() {
        let r = CaptureRing(seconds: 1, sampleRate: 100, maxCallbackFrames: 10)   // 100 frames
        var x: [Float] = (0..<250).map(Float.init)
        x.withUnsafeBufferPointer { p in
            for i in stride(from: 0, to: 250, by: 10) { r.write(p.baseAddress! + i, count: 10, hostTime: UInt64(1000 + i)) }
        }
        #expect(r.framesWritten == 250)
        let (ok, got) = r.copy(from: 200, count: 50)
        #expect(ok == .ok)
        #expect(got == Array(x[200..<250]))
        #expect(r.copy(from: 100, count: 10).0 == .lost)        // overwritten
        #expect(r.copy(from: 245, count: 10).0 == .notYet)      // not written
        x = []
    }

    @Test func hostTimeMapsBothWays() {
        let rate = 48_000.0
        let r = CaptureRing(seconds: 2, sampleRate: rate, maxCallbackFrames: 480)
        let base = HostClock.now
        let z = [Float](repeating: 0, count: 480)
        z.withUnsafeBufferPointer { p in
            for i in 0..<100 { r.write(p.baseAddress!, count: 480, hostTime: HostClock.add(seconds: Double(i * 480) / rate, to: base)) }
        }
        let h = r.hostTime(ofFrame: 12_345)!
        #expect(abs(HostClock.seconds(from: base, to: h) - 12_345 / rate) < 1e-6)
        #expect(abs(r.frame(atHostTime: h)! - 12_345) <= 1)
    }

    @Test func callbackLongerThanRingKeepsItsTail() {
        let r = CaptureRing(seconds: 1, sampleRate: 10, maxCallbackFrames: 10)   // 10 frames
        let x: [Float] = (0..<25).map(Float.init)
        x.withUnsafeBufferPointer { r.write($0.baseAddress!, count: 25, hostTime: 1) }
        #expect(r.copy(from: 15, count: 10).1 == Array(x[15..<25]))
    }
}
}

extension OneAtATime {
@Suite struct PreRollTests {
    let g = VADGeometry(windowSamples: 4096, hopSamples: 4096, sampleRate: 16_000, onsetWindows: 1)

    @Test func structuralLatencyIsTheWindowGeometry() {
        #expect(abs(g.structuralLatency - 0.512) < 1e-9)         // window + one hop of alignment
        let g3 = VADGeometry(windowSamples: 512, hopSamples: 256, sampleRate: 16_000, onsetWindows: 3)
        #expect(abs(g3.structuralLatency - Double(512 + 3 * 256) / 16_000) < 1e-9)
    }

    @Test func floorHoldsUntilObservationsExceedIt() {
        let small = VADGeometry(windowSamples: 512, hopSamples: 512, sampleRate: 16_000, onsetWindows: 1)
        var e = PreRollEstimator(geometry: small, floorMs: 500, ceilingMs: 3000)
        #expect(abs(e.preRollSeconds - 0.5) < 1e-9)             // floor > 64 ms structural
        for _ in 0..<20 { e.observe(delay: 0.6) }               // consistently late onsets
        #expect(e.preRollSeconds > 0.6)                          // srtt + 4·rttvar > the observation
        #expect(e.preRollSeconds < 1.0)
        let silero = PreRollEstimator(geometry: g, floorMs: 500, ceilingMs: 3000)
        #expect(abs(silero.preRollSeconds - 0.512) < 1e-9)       // geometry above the floor wins
    }

    @Test func jitterWidensTheMargin() {
        var steady = PreRollEstimator(geometry: g, floorMs: 0, ceilingMs: 3000)
        var jittery = PreRollEstimator(geometry: g, floorMs: 0, ceilingMs: 3000)
        for i in 0..<40 {
            steady.observe(delay: 0.4)
            jittery.observe(delay: i % 2 == 0 ? 0.2 : 0.6)
        }
        #expect(jittery.preRollSeconds > steady.preRollSeconds)
    }

    @Test func ceilingBoundsItAndOutliersAreIgnored() {
        var e = PreRollEstimator(geometry: g, floorMs: 500, ceilingMs: 800)
        e.observe(delay: 5.0)                                    // a trace that found the wrong onset
        #expect(e.observations == 0)
        for _ in 0..<10 { e.observe(delay: 0.79) }
        #expect(e.preRollSeconds <= 0.8 + 1e-9)
    }

    @Test func traceBackFindsTheTrueOnset() {
        var n = Noise(7)
        let rate = 16_000.0
        let truth = 9_000
        var x = n.block(16_000, 0.002)                          // room tone
        for i in truth..<16_000 { x[i] += Float(0.2 * sin(2 * .pi * 200 * Double(i) / rate)) }
        let r = OnsetTraceBack.trace(x, sampleRate: rate, snrDb: 6)!
        #expect(abs(r.onsetIndex - truth) <= Int(0.011 * rate))  // within one 10 ms frame
    }

    @Test func traceBackToleratesAStopClosure() {
        var n = Noise(9)
        let rate = 16_000.0
        var x = n.block(16_000, 0.002)
        for i in 6_000..<16_000 where !(9_000..<9_240).contains(i) {   // 15 ms closure inside the word
            x[i] += Float(0.2 * sin(2 * .pi * 220 * Double(i) / rate))
        }
        let r = OnsetTraceBack.trace(x, sampleRate: rate, snrDb: 6)!
        #expect(abs(r.onsetIndex - 6_000) <= 200)
    }
}
}

extension OneAtATime {
@Suite struct EchoContaminationTests {
    let rate = 16_000.0

    /// The reference through a short room: delay + two reflections.
    func room(_ r: [Float], delay: Int) -> [Float] {
        var y = [Float](repeating: 0, count: r.count)
        for i in 0..<r.count {
            var v: Float = 0
            if i >= delay { v += 0.6 * r[i - delay] }
            if i >= delay + 37 { v += 0.25 * r[i - delay - 37] }
            if i >= delay + 101 { v -= 0.1 * r[i - delay - 101] }
            y[i] = v
        }
        return y
    }

    @Test func independentSignalsAreClean() {
        var a = Noise(1), b = Noise(2)
        let raw = a.block(48_000, 0.1), ref = b.block(48_000, 0.3)
        let c = EchoContaminationEstimator.estimate(raw: raw, reference: ref, sampleRate: rate, maxDelayMs: 120, overlapMs: 3000)
        #expect(c.basis == "measured")
        #expect(c.coherentFraction < 0.05)
    }

    @Test func pureEchoIsFullyContaminatedWhateverThePath() {
        var b = Noise(3)
        let ref = b.block(48_000, 0.3)
        let raw = room(ref, delay: 640)                          // 40 ms acoustic path
        let c = EchoContaminationEstimator.estimate(raw: raw, reference: ref, sampleRate: rate, maxDelayMs: 120, overlapMs: 3000)
        #expect(c.coherentFraction > 0.85)
    }

    @Test func halfEchoReadsAboutHalf() {
        var a = Noise(41), b = Noise(97)
        let ref = b.block(64_000, 0.3)
        let echo = room(ref, delay: 320)
        var pe: Float = 0; for v in echo { pe += v * v }
        let user = a.block(64_000, 1)
        var pu: Float = 0; for v in user { pu += v * v }
        let g = sqrt(pe / pu)
        let raw = zip(echo, user).map { $0 + g * $1 }            // equal power
        let c = EchoContaminationEstimator.estimate(raw: raw, reference: ref, sampleRate: rate, maxDelayMs: 120, overlapMs: 4000)
        #expect(c.coherentFraction > 0.35)
        #expect(c.coherentFraction < 0.65)
    }

    @Test func noReferenceAndTooShortAreSaidSo() {
        var a = Noise(6)
        let raw = a.block(16_000, 0.1)
        #expect(EchoContaminationEstimator.estimate(raw: raw, reference: [Float](repeating: 0, count: raw.count),
                                                    sampleRate: rate, maxDelayMs: 120, overlapMs: 0).basis == "no_reference")
        let short = Array(raw.prefix(5_000))
        #expect(EchoContaminationEstimator.estimate(raw: short, reference: short, sampleRate: rate,
                                                    maxDelayMs: 120, overlapMs: 300).basis == "too_short")
    }

    @Test func blockLengthFollowsTheEchoPath() {
        #expect(EchoContaminationEstimator.blockLength(maxDelayMs: 120, sampleRate: 16_000) == 8192)
        #expect(EchoContaminationEstimator.blockLength(maxDelayMs: 30, sampleRate: 16_000) == 2048)
    }
}
}

extension OneAtATime {
@Suite struct WhisperLogMelTests {
    /// Values computed by transformers 4.57.6 `WhisperFeatureExtractor(chunk_length=8)`
    /// with `do_normalize=True` on this exact signal, left-padded to 8 s
    /// (scratch script `melref.py`, reproduced in the test's doc).
    static let reference: [(Int, Int, Float)] = [
        (0, 0, -0.286185), (0, 799, 0.941980), (10, 500, 1.098294), (20, 700, -0.109710),
        (40, 650, -0.042103), (79, 799, 0.003173), (5, 520, 1.713807), (30, 400, -0.286185),
        (60, 780, -0.286185), (12, 610, 0.293514),
    ]

    @Test func matchesTheReferenceExtractor() {
        let n = 3 * 16_000
        let x: [Float] = (0..<n).map { i in
            let t = Double(i) / 16_000
            return Float(0.3 * sin(2 * .pi * 220 * t) + 0.1 * sin(2 * .pi * 1375 * t + 0.5) * t)
        }
        let m = WhisperLogMel(frames: 800)
        let f = m.features(x)
        #expect(f.count == 80 * 800)
        for (mel, t, want) in Self.reference {
            #expect(abs(f[mel * 800 + t] - want) < 2e-3, "mel \(mel) frame \(t): \(f[mel * 800 + t]) vs \(want)")
        }
        let mean = f.reduce(0, +) / Float(f.count)
        #expect(abs(mean - -0.1427813) < 2e-3)
    }
}
}

extension OneAtATime {
@Suite struct SplitTapProbeTests {
    /// The first live run read drift -1000 ppm (48050 vs 48002 frames/s), the
    /// second 0: a start-up burst inside a whole-run average. The probe fits
    /// rates over the STEADY window only.
    @Test func aStartUpBurstIsDiscardedAndTheSteadyRatesAreFitted() {
        var s: [(t: Double, p: Int64, r: Int64)] = []
        var p: Int64 = 0, r: Int64 = 0
        for i in 0..<100 {
            let t = Double(i) * 0.1
            if i > 0 {
                p += 4800
                r += i <= 3 ? 4800 + 2400 : 4800           // the raw client delivers a queued burst first
            }
            s.append((t, p, r))
        }
        let (start, pr, rr) = SplitTapProbe.steadyRates(s, quantum: 512, nominal: (48_000, 48_000))
        #expect(start >= 3 && start <= 5)
        #expect(abs(pr - 48_000) < 1 && abs(rr - 48_000) < 1)
        #expect(abs((rr / 48_000 - pr / 48_000) * 1e6) < 20)    // the burst no longer reads as drift
    }

    @Test func theAlignmentLedgerIsPerDeviceAndLatestWins() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("s5T-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        SplitTapLedger.append(directory: dir, device: "MacBook Pro Microphone", alignmentMs: -21, driftPpm: 0, correlation: 0.6)
        SplitTapLedger.append(directory: dir, device: "AirPods", alignmentMs: -80, driftPpm: 0, correlation: 0.4)
        SplitTapLedger.append(directory: dir, device: "MacBook Pro Microphone", alignmentMs: -20.5, driftPpm: 0, correlation: 0.5)
        #expect(SplitTapLedger.latestAlignmentMs(directory: dir, device: "MacBook Pro Microphone") == -20.5)
        #expect(SplitTapLedger.latestAlignmentMs(directory: dir, device: "AirPods") == -80)
        #expect(SplitTapLedger.latestAlignmentMs(directory: dir, device: "USB mic") == nil)
    }

    @Test func oneRawChannelIsTakenNeverAMix() {
        let ring = CaptureRing(seconds: 1, sampleRate: 100, maxCallbackFrames: 10)
        let sink = CaptureSink(ring: ring, channel: 1)
        // Three deinterleaved channels: 1.0, 7.0, 3.0 (mean 3.67, sum 11).
        let abl = AudioBufferList.allocate(maximumBuffers: 3)
        defer { free(abl.unsafeMutablePointer) }
        var bufs: [UnsafeMutablePointer<Float>] = []
        for c in 0..<3 {
            let b = UnsafeMutablePointer<Float>.allocate(capacity: 10)
            b.initialize(repeating: [1, 7, 3][c], count: 10)
            bufs.append(b)
            abl[c] = AudioBuffer(mNumberChannels: 1, mDataByteSize: 40, mData: b)
        }
        sink.ingest(abl.unsafePointer, frames: 10, hostTime: 1)
        #expect(ring.copy(from: 0, count: 10).1 == [Float](repeating: 7, count: 10))   // channel 1 alone
        for b in bufs { b.deallocate() }
    }
}
}
