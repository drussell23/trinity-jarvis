import Foundation
import Testing
@testable import JARVISAudio

/// Speech-like test audio: noise shaped by a slow syllable envelope and a
/// few resonances, seeded so a run is repeatable.
struct AlignSynth {
    var state: UInt64
    init(_ seed: UInt64) { state = seed &* 6364136223846793005 &+ 1442695040888963407 }
    mutating func uniform() -> Double {
        state = state &* 6364136223846793005 &+ 1442695040888963407
        return Double(state >> 11) / Double(1 << 53)
    }
    mutating func gauss() -> Float {
        let u = max(1e-12, uniform()), v = uniform()
        return Float((-2 * log(u)).squareRoot() * cos(2 * .pi * v))
    }
    mutating func speech(_ n: Int, rate: Double = 16_000) -> [Float] {
        var out = [Float](repeating: 0, count: n)
        var y1: Float = 0, y2: Float = 0
        for i in 0..<n {
            let t = Double(i) / rate
            let env = Float(0.5 + 0.5 * sin(2 * .pi * 4 * t))           // syllables
            let x = gauss() * env
            let y = x + 1.6 * y1 - 0.8 * y2                             // a formant-like resonance
            y2 = y1; y1 = y
            out[i] = y * 0.05
        }
        return out
    }
    mutating func noise(_ n: Int, level: Float) -> [Float] { (0..<n).map { _ in gauss() * level } }
}

/// `x` delayed by `d` samples (zeros in front; a negative d advances it).
func delayed(_ x: [Float], by d: Int) -> [Float] {
    if d >= 0 { return [Float](repeating: 0, count: d) + x.dropLast(d) }
    return Array(x.dropFirst(-d)) + [Float](repeating: 0, count: -d)
}

/// The room: a direct path plus decaying reflections.
func reverberant(_ x: [Float], taps: [(Int, Float)]) -> [Float] {
    var y = x
    for (d, g) in taps where d > 0 { for i in d..<x.count { y[i] += g * x[i - d] } }
    return y
}

extension OneAtATime {
struct TapAlignmentTests {
    @Test(arguments: [0, 48, -48, 330, -330, 5_024])                      // 0, ±3 ms, ±20.6 ms, 314 ms
    func theDelayBetweenTheTapsIsFoundWhereItIs(_ d: Int) {
        var s = AlignSynth(UInt64(abs(d) + 1))
        let processed = s.speech(32_000)
        let raw = delayed(processed, by: d)
        let e = GccPhat.estimate(reference: processed, signal: raw, maxLag: 6_000)
        #expect(e?.lag == d && (e?.psr ?? 0) > 50 && e?.atEdge == false, "\(String(describing: e))")
        if d == 0 { #expect(e?.psr.isInfinite == true) }      // the peak is all there is: its own lobe is not a sidelobe
    }

    @Test(arguments: [1_000, -1_000])
    func aPeakAtEitherEndOfTheSearchIsAtItsEdge(_ d: Int) {
        var s = AlignSynth(5)
        let processed = s.speech(32_000)
        let e = GccPhat.estimate(reference: processed, signal: delayed(processed, by: d), maxLag: 1_000)
        #expect(e?.lag == d && e?.atEdge == true, "\(String(describing: e))")
        let inside = GccPhat.estimate(reference: processed, signal: delayed(processed, by: d), maxLag: 1_001)
        #expect(inside?.atEdge == false)
    }

    @Test func aReverberantRoomAndItsNoiseStillGiveTheDirectPath() {
        var s = AlignSynth(7)
        let processed = s.speech(32_000)
        let room = reverberant(processed, taps: [(160, 0.6), (420, 0.4), (900, 0.25), (1_700, 0.15)])
        let raw = zip(delayed(room, by: 336), s.noise(32_000, level: 0.01)).map { $0 + $1 }
        let e = GccPhat.estimate(reference: processed, signal: raw, maxLag: 2_000)
        #expect(e?.lag == 336, "\(String(describing: e))")
    }

    @Test func aDelayBeyondTheSearchWindowIsAPeakAtItsEdge() {
        var s = AlignSynth(3)
        let processed = s.speech(32_000)
        let e = GccPhat.estimate(reference: processed, signal: delayed(processed, by: 5_000), maxLag: 1_000)
        #expect(e?.atEdge == true || (e?.psr ?? 0) < 6, "\(String(describing: e))")
    }

    /// A click, and the same click 100 samples on, in 128: the transform must
    /// have room for the search, or 100 late reads as 28 early.
    @Test(arguments: [1, 128]) func aLongSearchNeverWrapsRound(_ count: Int) {
        var early = [Float](repeating: 0, count: count), late = [Float](repeating: 0, count: 128)
        early[0] = 0.001; late[100] = 0.001                               // and however quiet
        #expect(GccPhat.estimate(reference: early, signal: late, maxLag: 100)?.lag == 100)
    }

    /// A delay between two samples is shared by two neighbours: neither counts
    /// against the other, and a frequency the click does not have says nothing.
    @Test func aDelayBetweenTwoSamplesIsOnePeak() {
        var late = [Float](repeating: 0, count: 64)
        late[10] = 1; late[11] = 1
        let e = GccPhat.estimate(reference: [1], signal: late, maxLag: 20)
        #expect(e?.lag == 10 || e?.lag == 11)
        #expect(abs((e?.psr ?? 0) - 10.94) < 0.2, "\(String(describing: e))")
    }

    @Test func silenceOrTooLittleAudioSaysNothing() {
        let quiet = [Float](repeating: 0, count: 16_000)
        #expect(GccPhat.estimate(reference: quiet, signal: quiet, maxLag: 100) == nil)
        #expect(GccPhat.estimate(reference: [1, 2], signal: [1, 2], maxLag: 1) == nil)
        #expect(GccPhat.estimate(reference: [Float](repeating: 1, count: 100), signal: [Float](repeating: 1, count: 100),
                                 maxLag: 0) == nil)
    }

    /// Two taps with nothing in common -- headphones (the speech never
    /// reached this microphone), a mute, the TV on one side only: the PSR of
    /// unrelated audio. The policy's bar (`tap_alignment_min_psr`) sits above
    /// this null.
    @Test func unrelatedAudioStaysUnderThePolicyBar() {
        var worst = 0.0
        for seed in 1...40 {
            var s = AlignSynth(UInt64(seed) * 977)
            if let e = GccPhat.estimate(reference: s.speech(32_000), signal: s.speech(32_000), maxLag: 6_000) {
                worst = max(worst, e.psr)
            }
        }
        let bar = AudioDaemonConfig.load(environment: ["HOME": "/tmp"]).tapAlignmentMinPsr
        #expect(worst < bar, "null PSR up to \(worst), bar \(bar)")
        print("TAP_ALIGNMENT_NULL_PSR_MAX \(worst)")
    }

    /// The user's speech through the room, at SNRs down to the noise's own
    /// level, still stands far above the null.
    @Test(arguments: [0.005, 0.02, 0.05])
    func realSpeechInARoomStandsAboveTheBar(_ noise: Float) {
        var s = AlignSynth(11)
        let processed = s.speech(32_000)
        let room = reverberant(processed, taps: [(160, 0.6), (420, 0.4), (900, 0.25)])
        let raw = zip(delayed(room, by: -330), s.noise(32_000, level: noise)).map { $0 + $1 }
        let e = GccPhat.estimate(reference: processed, signal: raw, maxLag: 6_000)
        let bar = AudioDaemonConfig.load(environment: ["HOME": "/tmp"]).tapAlignmentMinPsr
        #expect(e?.lag == -330 && (e?.psr ?? 0) >= bar, "\(String(describing: e)) at noise \(noise)")
        print("TAP_ALIGNMENT_REAL_PSR noise=\(noise) psr=\(e?.psr ?? -1)")
    }

    // MARK: the route

    @Test func aRouteIsBothDevicesTheirTransportsAndBothRates() {
        var f = GraphFormat(processedRate: 48_000, rawRate: 24_000, inputChannels: 1, maxFramesPerCallback: 512,
                            inputDevice: "AirPods", outputDevice: "AirPods", inputDeviceUID: "in-uid",
                            inputTransport: "bluetooth", outputDeviceUID: "out-uid", outputTransport: "bluetooth")
        #expect(f.routeKey == "in-uid|bluetooth|out-uid|bluetooth|48000|24000")
        let base = f.routeKey
        f.outputDeviceUID = "speakers"; #expect(f.routeKey != base)               // another output, same mic
        f = GraphFormat(processedRate: 48_000, rawRate: 48_000, inputChannels: 1, maxFramesPerCallback: 512,
                        inputDevice: "Mic", outputDevice: "Speakers")
        #expect(f.routeKey == "Mic||Speakers||48000|48000")                         // no UID: the names
    }
}
}
