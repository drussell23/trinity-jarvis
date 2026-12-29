//  StopFadeTests.swift
//
//  Daniel's stop is a fade, not a cut: the arithmetic (held to the samples the
//  Rust core gives for the same input), the unit in a real engine's render
//  path, and what the mouth does around it -- the stop still decided at once,
//  the player stopped when the fade has left the speaker, the echo reference
//  exactly what was played, the next utterance scheduled after it.

@preconcurrency import AVFoundation
import Foundation
import JARVISAudioRT
import Testing
@testable import JARVISAudio

private func maxStep(_ x: ArraySlice<Float>) -> Float {
    var worst: Float = 0
    var previous: Float?
    for v in x {
        if let p = previous { worst = max(worst, abs(v - p)) }
        previous = v
    }
    return worst
}

/// One quantum as the unit's render block runs the envelope: what to pull is
/// planned (the command is read there), then the frames are rendered.
@discardableResult
private func quantum(_ fade: UnsafeMutablePointer<jarvis_stop_fade>, _ x: inout [Float], _ sample: Int64, _ host: UInt64,
                     _ gains: inout [Float]) -> Int32 {
    _ = jarvis_stop_fade_plan(fade, Int64(x.count))
    return jarvis_stop_fade_render(fade, &x, Int64(x.count), sample, host, &gains, nil)
}

/// The fade as its definition reads, in plain Swift -- what the C is held to.
private func fadedByDefinition(_ x: [Float], start: Int, total: Int, snap: Int) -> (samples: [Float], end: Int, snapped: Bool) {
    var out = x
    let snap = min(snap, total)
    var k = 0, last: Float?, end = x.count, snapped = false, done = total == 0
    for i in start..<x.count {
        if done { out[i] = 0; continue }
        let v = x[i].isFinite ? x[i] : 0
        let crossed = last.map { v == 0 || ($0 < 0) != (v < 0) } ?? (v == 0)
        if k + snap >= total, crossed, k > 0 { done = true; snapped = true; end = i; out[i] = 0; continue }
        out[i] = v * Float(0.5 * (1 + cos(Double.pi * Double(k) / Double(total))))
        last = v
        k += 1
        if k >= total { done = true; end = i + 1 }
    }
    if total == 0 { end = start }
    return (out, end, snapped)
}

extension OneAtATime {
@Suite struct StopFadeArithmeticTests {
    private func tone(_ n: Int, hz: Double, amplitude: Float, rate: Double = 48_000) -> [Float] {
        (0..<n).map { amplitude * Float(sin(2 * Double.pi * hz * Double($0) / rate)) }
    }

    private func apply(_ x: [Float], start: Int, total: Int, snap: Int) -> (samples: [Float], end: Int, snapped: Bool, complete: Bool) {
        var y = x
        var snapped: Int32 = 0, complete: Int32 = 0
        let carried = y.withUnsafeMutableBufferPointer { b in
            jarvis_stop_fade_apply(b.baseAddress! + start, Int64(b.count - start), Int64(total), Int64(snap), &snapped, &complete)
        }
        return (y, start + Int(carried), snapped != 0, complete != 0)
    }

    /// The numbers `jarvis_dsp_core` (Rust) gives for the same input
    /// (`backend/audio/dsp_core.py`, 2026-11-16): the two are one arithmetic.
    @Test func theSamplesAreTheRustCoresSamples() {
        let r = apply(tone(4800, hz: 100, amplitude: 0.8), start: 10, total: 720, snap: 360)
        #expect(r.end == 481 && r.snapped && r.complete)
        let expected: [(Int, Float)] = [(10, 0.10442095249891281), (11, 0.1147935539484024), (100, 0.7433299422264099),
                                        (370, -0.39657795429229736), (479, -0.0028384842444211245)]
        for (i, v) in expected { #expect(abs(r.samples[i] - v) <= 1e-7, "sample \(i): \(r.samples[i]) vs \(v)") }
        #expect(abs(Double(r.samples.reduce(0) { $0 + abs($1) }) - 177.64158630371094) < 1e-3)
        let dc = apply([Float](repeating: 0.5, count: 1000), start: 0, total: 720, snap: 240)
        #expect(dc.end == 720 && !dc.snapped && dc.complete)
        #expect(dc.samples[0] == 0.5 && abs(dc.samples[1] - 0.499997615814209) <= 1e-7 && abs(dc.samples[360] - 0.25) <= 1e-7)
        #expect(abs(dc.samples[719] - 2.379819761699764e-06) <= 1e-9 && dc.samples[720...].allSatisfy { $0 == 0 })
    }

    @Test func itIsTheFadeItsDefinitionDescribes() {
        var noise = [Float](repeating: 0, count: 6000)
        var seed: UInt64 = 0x9E37_79B9_7F4A_7C15
        for i in noise.indices {
            seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17
            noise[i] = Float(seed >> 40) / Float(1 << 24) * 2 - 1
        }
        let signals: [(String, [Float])] = [("tone", tone(6000, hz: 220, amplitude: 0.8)), ("low", tone(6000, hz: 60, amplitude: 0.9)),
                                            ("noise", noise), ("dc", [Float](repeating: 0.4, count: 6000))]
        for (name, x) in signals {
            for (start, total, snap) in [(0, 720, 240), (100, 240, 0), (3000, 720, 720), (5, 1, 1), (0, 0, 0), (5900, 720, 240)] {
                let got = apply(x, start: start, total: total, snap: snap)
                let want = fadedByDefinition(x, start: start, total: total, snap: snap)
                #expect(got.end == want.end && got.snapped == want.snapped, "\(name) \(start)/\(total)/\(snap)")
                #expect(zip(got.samples, want.samples).allSatisfy { abs($0 - $1) <= 1e-6 }, "\(name) \(start)/\(total)/\(snap)")
                #expect(got.samples[..<start] == x[..<start])
                if total > 0, start < x.count { #expect(got.samples[start] == x[start]) }        // it begins at full level
                if got.complete { #expect(got.samples[got.end...].allSatisfy { $0 == 0 }) }      // and ends in silence
                if total > 0 {
                    let peak = x.map(abs).max() ?? 0
                    let bound = maxStep(x[...]) + peak * Float.pi / (2 * Float(total))
                    #expect(maxStep(got.samples[max(0, start - 1)...]) <= bound * 1.0001, "\(name): the fade added a step")
                }
            }
        }
    }

    @Test func quantaOfAnySizeGiveTheSamplesOfOneBuffer() {
        let x = tone(5000, hz: 331, amplitude: 0.7)
        let whole = apply(x, start: 0, total: 720, snap: 180)
        for quantum in [1, 64, 128, 480, 512, 4096] {
            var y = x
            var gains = [Float](repeating: 9, count: quantum)
            var core = jarvis_fade_core()
            jarvis_fade_core_begin(&core, 720, 180)
            var at = 0
            while at < y.count {
                let n = min(quantum, y.count - at)
                y.withUnsafeMutableBufferPointer { b in _ = jarvis_fade_core_process(&core, b.baseAddress! + at, Int64(n), &gains) }
                at += n
            }
            #expect(y == whole.samples, "quantum \(quantum)")
        }
    }

    @Test func whatIsNotANumberIsNeverPlayedAndOtherChannelsFollowTheFirst() {
        var x = [Float](repeating: 0.5, count: 800)
        x[3] = .nan; x[4] = .infinity; x[790] = -.infinity
        let r = apply(x, start: 0, total: 720, snap: 0)
        #expect(r.samples.allSatisfy { $0.isFinite } && r.samples[790] == 0)
        // A second channel is given the first one's gains, frame for frame.
        var left = tone(600, hz: 200, amplitude: 0.5), right = [Float](repeating: 0.25, count: 600)
        right[7] = .nan
        var gains = [Float](repeating: 9, count: 600)
        var core = jarvis_fade_core()
        jarvis_fade_core_begin(&core, 240, 0)
        _ = jarvis_fade_core_process(&core, &left, 600, &gains)
        jarvis_fade_scale(&right, gains, 600)
        #expect(right[0] == 0.25 && right[7] == 0 && right[240...].allSatisfy { $0 == 0 })
        #expect(zip(right[1..<240], gains[1..<240]).enumerated().allSatisfy { $0.offset + 1 == 7 || abs($0.element.0 - 0.25 * $0.element.1) <= 1e-7 })
    }

    @Test func theRenderThreadsFadeIsArmedAndReleasedThroughAtomics() {
        let fade = UnsafeMutablePointer<jarvis_stop_fade>.allocate(capacity: 1)
        defer { fade.deallocate() }
        jarvis_stop_fade_init(fade)
        var gains = [Float](repeating: 9, count: 480)
        var block = [Float](repeating: 0.5, count: 480)
        #expect(quantum(fade, &block, 1000, 77, &gains) == 0)          // not armed: untouched
        #expect(block.allSatisfy { $0 == 0.5 } && jarvis_atomic_load_acquire(&fade.pointee.carried) == -1)
        jarvis_stop_fade_arm(fade, 720, 0)
        #expect(quantum(fade, &block, 1480, 78, &gains) == 1)
        #expect(block[0] == 0.5 && block[479] < 0.2 && jarvis_atomic_load_acquire(&fade.pointee.start_sample) == 1480)
        #expect(jarvis_atomic_load_acquire(&fade.pointee.carried) == -1)                    // still fading
        block = [Float](repeating: 0.5, count: 480)
        _ = quantum(fade, &block, 1960, 79, &gains)
        #expect(jarvis_atomic_load_acquire(&fade.pointee.carried) == 720 && block[240...].allSatisfy { $0 == 0 })
        block = [Float](repeating: 0.5, count: 480)
        _ = quantum(fade, &block, 2440, 80, &gains)
        #expect(block.allSatisfy { $0 == 0 })                                               // silence until released
        jarvis_stop_fade_release(fade)
        block = [Float](repeating: 0.5, count: 480)
        #expect(quantum(fade, &block, 2920, 81, &gains) == 0 && block.allSatisfy { $0 == 0.5 })
        jarvis_stop_fade_arm(fade, 0, 0)                                                    // no length: a cut
        _ = quantum(fade, &block, 3400, 82, &gains)
        #expect(block.allSatisfy { $0 == 0 } && jarvis_atomic_load_acquire(&fade.pointee.carried) == 0)
    }

    @Test func itRendersTheFormatsTheEngineConnectsItsNodesWith() {
        #expect(StopFadeUnit.supports(AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!))
        #expect(StopFadeUnit.supports(AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2)!))
        #expect(!StopFadeUnit.supports(AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 22_050, channels: 1, interleaved: false)!))
        #expect(!StopFadeUnit.supports(AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48_000, channels: 2, interleaved: true)!))
    }

    /// A player may mark its block "silence" and leave whatever was in it, or
    /// fail the pull: the mixer goes by the mark, and so must the unit before
    /// it. Going by the samples played stale audio as Daniel's voice -- which
    /// the room heard as him speaking while paused (2026-11-16: it failed
    /// `aPauseForSomeoneElseResumes` and
    /// `anOnsetNobodyCouldDecideDoesNotTeachTheEchoPath`).
    @Test func theUnitGoesByTheSilenceMarkNotByTheSamples() throws {
        let unit = try StopFadeUnit(componentDescription: StopFadeUnit.componentDescription)
        let f = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        try unit.inputBusses[0].setFormat(f)
        try unit.outputBusses[0].setFormat(f)
        unit.maximumFramesToRender = 512
        try unit.allocateRenderResources()
        defer { unit.deallocateRenderResources() }
        let render = unit.renderBlock
        func run(marked: Bool, status: OSStatus) -> (status: OSStatus, samples: [Float], silent: Bool) {
            var out = [Float](repeating: 9, count: 480)
            var flags = AudioUnitRenderActionFlags()
            var stamp = AudioTimeStamp()
            stamp.mFlags = .sampleTimeValid
            let result: OSStatus = out.withUnsafeMutableBufferPointer { b in
                var list = AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(
                    mNumberChannels: 1, mDataByteSize: UInt32(480 * MemoryLayout<Float>.size), mData: b.baseAddress))
                return render(&flags, &stamp, 480, 0, &list) { pulled, _, n, _, data in
                    let block = UnsafeMutableAudioBufferListPointer(data)[0].mData!.assumingMemoryBound(to: Float.self)
                    for i in 0..<Int(n) { block[i] = 0.5 }                // what the player left there
                    if marked { pulled.pointee.insert(.unitRenderAction_OutputIsSilence) }
                    return status
                }
            }
            return (result, out, flags.contains(.unitRenderAction_OutputIsSilence))
        }
        let voice = run(marked: false, status: noErr)
        #expect(voice.status == noErr && voice.samples.allSatisfy { $0 == 0.5 } && !voice.silent)
        let marked = run(marked: true, status: noErr)
        #expect(marked.status == noErr && marked.samples.allSatisfy { $0 == 0 } && marked.silent)
        let failed = run(marked: false, status: kAudioUnitErr_NoConnection)
        #expect(failed.status == noErr && failed.samples.allSatisfy { $0 == 0 } && failed.silent)
        #expect(run(marked: false, status: noErr).samples.allSatisfy { $0 == 0.5 })      // and voice again after
    }

    @Test func theSettingIsOneOnEveryPath() {
        func load(_ env: [String: String]) -> (Double, Double) {
            let c = AudioDaemonConfig.load(environment: env.merging(["HOME": NSTemporaryDirectory()]) { a, _ in a })
            return (c.stopFadeMs, c.stopFadeSnapMs)
        }
        #expect(load([:]) == (15, 5))
        #expect(load(["JARVIS_AUDIO_STOP_FADE_MS": "30"]) == (30, 10))                       // the backend's name
        #expect(load(["JARVIS_AUDIO_STOP_FADE_MS": "30", "JARVIS_AUDIOD_STOP_FADE_MS": "9"]) == (9, 3))   // the daemon's own wins
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "0"]) == (0, 0))                         // a cut
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "12", "JARVIS_AUDIOD_STOP_FADE_SNAP_MS": "2"]) == (12, 2))
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "soon"]) == (15, 5))                     // not a number: the default
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "-4"]) == (15, 5))
    }

    /// A pause and a resume are the same envelope: each setting falls back to
    /// the one before it, so one moves all three and each can be set alone.
    @Test func thePauseAndTheResumeFollowTheStopUnlessSetThemselves() {
        func load(_ env: [String: String]) -> [Double] {
            let c = AudioDaemonConfig.load(environment: env.merging(["HOME": NSTemporaryDirectory()]) { a, _ in a })
            return [c.pauseFadeMs, c.pauseFadeSnapMs, c.resumeFadeMs]
        }
        #expect(load([:]) == [15, 5, 15])
        #expect(load(["JARVIS_AUDIO_STOP_FADE_MS": "30"]) == [30, 10, 30])                   // the backend's name moves all
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "9"]) == [9, 3, 9])
        #expect(load(["JARVIS_AUDIOD_STOP_FADE_MS": "9", "JARVIS_AUDIOD_PAUSE_FADE_MS": "6"]) == [6, 2, 6])
        #expect(load(["JARVIS_AUDIOD_PAUSE_FADE_MS": "6", "JARVIS_AUDIOD_PAUSE_FADE_SNAP_MS": "1",
                      "JARVIS_AUDIOD_RESUME_FADE_MS": "24"]) == [6, 1, 24])
        #expect(load(["JARVIS_AUDIOD_PAUSE_FADE_MS": "0"]) == [0, 0, 0])                     // the player's own pause
        #expect(load(["JARVIS_AUDIOD_PAUSE_FADE_MS": "0", "JARVIS_AUDIOD_RESUME_FADE_MS": "8"]) == [0, 0, 8])
        #expect(load(["JARVIS_AUDIOD_PAUSE_FADE_MS": "-1", "JARVIS_AUDIOD_RESUME_FADE_MS": "x"]) == [15, 5, 15])
    }
}
}

/// An offline room whose mouth fades, with everything the engine rendered kept.
private final class FadeHarness: @unchecked Sendable {
    let q = DispatchQueue(label: "test.fade.control")
    let g: OfflineGraph
    let mouth: Mouth
    var host: UInt64
    private(set) var output: [Float] = []
    let format: AVAudioFormat

    /// A pause is the player's own (a cut) unless `pauseMs` says otherwise.
    /// `wrap`: a surface put between the mouth and the engine's.
    init(fadeMs: Double = 15, snapMs: Double = 5, pauseMs: Double = 0, pauseSnapMs: Double = 0,
         resumeMs: Double = 0, wrap: ((PlaybackSurface) -> PlaybackSurface)? = nil) throws {
        let queue = q
        g = try queue.sync { try OfflineGraph(queue: queue) }
        let surface: PlaybackSurface = wrap?(g.playback) ?? g.playback
        mouth = Mouth(surface: surface, queue: q, referenceTailSeconds: 0.5,
                      stopFadeSeconds: fadeMs / 1000, stopFadeSnapSeconds: snapMs / 1000,
                      pauseFadeSeconds: pauseMs / 1000, pauseFadeSnapSeconds: pauseSnapMs / 1000,
                      resumeFadeSeconds: resumeMs / 1000)
        host = HostClock.now
        format = AVAudioFormat(standardFormatWithSampleRate: g.rate, channels: 1)!
        queue.sync { g.onOutput = { [unowned self] b in self.output.append(contentsOf: b) } }
    }

    func render(quanta n: Int) {
        q.sync {
            for _ in 0..<n {
                g.renderQuantum(hostTime: host)
                host = HostClock.add(seconds: Double(g.quantum) / g.rate, to: host)
                mouth.poll()
            }
        }
    }

    /// A voice that never crosses zero: where it is cut, there is a step.
    func voice(seconds: Double, level: Float = 0.4, ripple: Float = 0.1, hz: Double = 180) -> AVAudioPCMBuffer {
        let n = Int(seconds * g.rate)
        let b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n))!
        b.frameLength = AVAudioFrameCount(n)
        for i in 0..<n { b.floatChannelData![0][i] = level + ripple * Float(sin(2 * Double.pi * hz * Double(i) / g.rate)) }
        return b
    }

    @discardableResult
    func say(_ id: String, _ buffer: AVAudioPCMBuffer) -> UtteranceTrack {
        q.sync {
            let t = mouth.enqueue(requestId: id, text: "words \(id)")
            try? mouth.add(format: format, to: t)
            mouth.add(buffer: buffer, to: t)
            mouth.finishRender(t)
            return t
        }
    }

    /// A voice that crosses zero, as speech does: every sample its own.
    func speech(seconds: Double, hz: Double = 233, amplitude: Float = 0.6) -> [Float] {
        (0..<Int(seconds * g.rate)).map { amplitude * Float(sin(2 * Double.pi * hz * Double($0 + 1) / g.rate)) }
    }

    func buffer(_ x: [Float]) -> AVAudioPCMBuffer {
        let b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(x.count))!
        b.frameLength = AVAudioFrameCount(x.count)
        for i in x.indices { b.floatChannelData![0][i] = x[i] }
        return b
    }

    /// Where on the output the first frame of *track* is heard: its player
    /// frame, plus the engine frame less the player frame.
    func delay(_ track: UtteranceTrack) throws -> Int {
        let anchor = try #require(q.sync { mouth.renderAnchor })
        return output.count - Int(anchor.playerFrame) + Int(try #require(track.firstPlayerFrame))
    }

    @discardableResult func pause() -> Double { q.sync { mouth.pause() } }
    @discardableResult func resume() -> Double { q.sync { mouth.resume() } }
    var paused: Bool { q.sync { mouth.isPaused } }
    var audible: Bool { q.sync { mouth.isAudible } }
    func reference(fromPlayerFrame a: Int, count: Int) -> [Float] {
        q.sync { mouth.reference(fromPlayerFrame: Int64(a), count: count) }.samples
    }

    func stop() -> StopReport { q.sync { mouth.stop(reason: "barge_in", requestedAt: HostClock.now) } }
    var stopping: Bool { q.sync { mouth.isStopping } }
    var playing: Bool { q.sync { g.playback.isPlaying } }
}

/// What the speaker gets when a voice `x` is paused at output frame `pauseAt`
/// (fade to silence over `total`, ending on a zero crossing inside the last
/// `snap`), held, and resumed at output frame `resumeAt` (fade in over
/// `comeBack`): as the definition reads. `silentFrom` is the frame of `x` he
/// goes on with -- the first that was not played before the pause.
private func pausedAndResumed(_ x: [Float], pauseAt: Int, total: Int, snap: Int, resumeAt: Int?, comeBack: Int,
                              count: Int) -> (samples: [Float], silentFrom: Int) {
    let out = fadedByDefinition(x, start: pauseAt, total: total, snap: snap)
    var y = [Float](repeating: 0, count: count)
    for t in 0..<min(count, out.end) { y[t] = out.samples[t] }
    if let resumeAt {
        for t in resumeAt..<count {
            let j = t - resumeAt
            guard out.end + j < x.count else { break }
            y[t] = x[out.end + j] * jarvis_fade_gain(Int64(comeBack), 0, 1, Int64(j))
        }
    }
    return (y, out.end)
}

/// The envelope over a voice `x`, frame by frame as its definition reads:
/// `events` are (frame of the output, pause or not) -- a pause fades from the
/// level reached to silence (ending on a zero crossing inside the last `snap`)
/// and holds the voice's place; a resume fades back in from the level reached
/// over `comeBack`. Returns what is played at each output frame, and what was
/// played of each frame of the voice, in its own order (Daniel's reference).
private func envelope(_ x: [Float], events: [(at: Int, pause: Bool)], total: Int, snap: Int, comeBack: Int,
                      count: Int) -> (output: [Float], played: [Float]) {
    var y = [Float](repeating: 0, count: count), played: [Float] = []
    var at = 0, level: Float = 1, holding = false
    var ramp: (total: Int, snap: Int, from: Float, to: Float, pos: Int, last: Float?)? = nil
    for t in 0..<count {
        for e in events where e.at == t {
            if e.pause { if !holding { ramp = (total, min(snap, total), level, 0, 0, nil) } }
            else { holding = false; ramp = (comeBack, 0, level, 1, 0, nil) }
        }
        guard !holding, at < x.count else { continue }
        let v = x[at]
        var g: Float = 1
        if var r = ramp {
            if r.to == 0, r.pos + r.snap >= r.total, r.pos > 0,
               let last = r.last, v == 0 || (last < 0) != (v < 0) {
                holding = true; level = 0; ramp = nil; continue          // the frame is kept, not played
            }
            g = jarvis_fade_gain(Int64(r.total), r.from, r.to, Int64(r.pos))
            r.pos += 1; r.last = v
            ramp = r
            if r.pos >= r.total { ramp = nil; if r.to == 0 { holding = true } }
        }
        level = g
        y[t] = v * g
        played.append(v * g)
        at += 1
    }
    return (y, played)
}

private func close(_ a: some Sequence<Float>, _ b: some Sequence<Float>, within e: Float = 1e-6) -> Bool {
    zip(a, b).allSatisfy { abs($0 - $1) <= e }
}

/// The engine's surface, except that where a ramp began is reported only
/// from the poll after the one that first sees its frames rendered -- the
/// real-time race: the player's render position is updated before the stage
/// has stored where its fade began.
private final class LateStartSurface: PlaybackSurface, @unchecked Sendable {
    let inner: PlaybackSurface
    var hideStarts = false
    init(_ inner: PlaybackSurface) { self.inner = inner }
    func prepare(format: AVAudioFormat) throws { try inner.prepare(format: format) }
    func schedule(_ buffer: AVAudioPCMBuffer, atPlayerFrame frame: Int64) { inner.schedule(buffer, atPlayerFrame: frame) }
    func play() { inner.play() }
    func pause() { inner.pause() }
    func stop() { inner.stop() }
    var isPlaying: Bool { inner.isPlaying }
    var renderedPlayerFrame: Int64? { inner.renderedPlayerFrame }
    var renderAnchor: (hostTime: UInt64, playerFrame: Int64)? { inner.renderAnchor }
    var outputLatency: Double { inner.outputLatency }
    var schedulingLeadFrames: Int64 { inner.schedulingLeadFrames }
    func beginFade(frames: Int, snap: Int) -> Bool { inner.beginFade(frames: frames, snap: snap) }
    var fadeOutcome: (startPlayerFrame: Int64, frames: Int)? { hideStarts ? nil : inner.fadeOutcome }
    func endFade() { inner.endFade() }
    var fadeUnavailable: String { inner.fadeUnavailable }
    var fadeBegun: (startPlayerFrame: Int64, from: Float)? { hideStarts ? nil : inner.fadeBegun }
    func beginHold(frames: Int, snap: Int) -> Bool { inner.beginHold(frames: frames, snap: snap) }
    func endHold(frames: Int) { inner.endHold(frames: frames) }
    var holdEnded: (startPlayerFrame: Int64, from: Float)? { hideStarts ? nil : inner.holdEnded }
}

extension OneAtATime {
@Suite(.serialized) struct PauseResumeFadeTests {
    /// The pause as the daemon always did it, beside the pause through the
    /// stage: the player's own pause leaves the voice's level one sample and
    /// nothing the next, and its resume the same step upwards.
    @Test func aPausedVoiceFadesWhereThePlayersOwnPauseLeavesAStep() throws {
        let cut = try FadeHarness()
        let dc = cut.voice(seconds: 2)                                    // never crosses zero: a cut is a step
        cut.say("a", dc)
        cut.render(quanta: 30)
        #expect(cut.pause() == 0)
        cut.render(quanta: 10)
        cut.resume()
        cut.render(quanta: 10)
        #expect(maxStep(cut.output[...]) >= 0.29 && !cut.paused)

        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 15)
        h.say("a", h.voice(seconds: 2))
        h.render(quanta: 30)
        let before = maxStep(h.output[...])
        let at = h.output.count
        #expect(h.pause() == 15 && h.paused && !h.audible)
        h.render(quanta: 10)
        #expect(h.playing)                                                // held by the stage: his player is not paused
        #expect(h.output[(at + 720)...].allSatisfy { $0 == 0 })
        let resumedAt = h.output.count
        #expect(h.resume() == 15 && !h.paused)
        h.render(quanta: 10)
        #expect(h.audible && h.output[(resumedAt + 720)...].allSatisfy { $0 > 0.29 })
        // The whole run has no step beyond the voice's own and the ramps' slope.
        #expect(maxStep(h.output[...]) <= before + 0.5 * Float.pi / (2 * 720) * 1.01)
    }

    /// Not one frame is lost or played twice: he goes on with the frame after
    /// the last one played, however long he was held. (A player faded out and
    /// then paused runs on past the silence until the pause takes effect; on
    /// resume those frames are gone -- a clipped syllable.)
    @Test func heGoesOnWithTheFrameAfterTheLastOnePlayed() throws {
        for heldQuanta in [1, 2, 25, 200] {
            let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 10)
            let x = h.speech(seconds: 3)
            let track = h.say("a", h.buffer(x))
            h.render(quanta: 30)
            let d = try h.delay(track)
            #expect(close(h.output[d...], x))                             // the voice itself before the pause
            let pauseAt = h.output.count
            h.pause()
            h.render(quanta: 2 + heldQuanta)
            let resumeAt = h.output.count
            h.resume()
            h.render(quanta: 40)
            let want = pausedAndResumed(x, pauseAt: pauseAt - d, total: 720, snap: 240, resumeAt: resumeAt - d,
                                        comeBack: 480, count: h.output.count - d)
            #expect(close(h.output[d...], want.samples), "held \(heldQuanta) quanta")
            // It ended on a zero crossing of the voice, inside the fade's last third...
            let k = want.silentFrom - (pauseAt - d)
            #expect(k > 480 && k < 720 && (x[want.silentFrom - 1] < 0) != (x[want.silentFrom] < 0))
            // ...he was silent for all of the hold, and came back with that very frame.
            #expect(h.output[(want.silentFrom + d)..<resumeAt].allSatisfy { $0 == 0 })
            #expect(h.output[resumeAt] == 0 && abs(h.output[resumeAt + 479] / x[want.silentFrom + 479] - 1) < 1e-3)
            #expect(close(h.output[(resumeAt + 480)...], x[(want.silentFrom + 480)...]))
        }
    }

    /// Daniel's reference is what left the speaker: the faded tail before the
    /// pause, the fade back in after it, the voice itself elsewhere -- and
    /// the anchor history says he was silent while he was held.
    @Test func theEchoReferenceFollowsBothRamps() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 15)
        let x = h.speech(seconds: 3)
        let track = h.say("a", h.buffer(x))
        h.render(quanta: 30)
        let d = try h.delay(track)
        let first = Int(try #require(track.firstPlayerFrame))
        let pauseAt = h.output.count
        h.pause()
        h.render(quanta: 20)
        let heldHost = h.host
        let resumeAt = h.output.count
        #expect(h.q.sync { h.mouth.heardPlayerFrame(atHostTime: heldHost) } == nil)        // silent while held
        h.resume()
        h.render(quanta: 30)
        #expect(h.q.sync { h.mouth.heardPlayerFrame(atHostTime: h.host) } != nil)          // and speaking again
        let want = pausedAndResumed(x, pauseAt: pauseAt - d, total: 720, snap: 240, resumeAt: resumeAt - d,
                                    comeBack: 720, count: h.output.count - d)
        // What was played, in the order of the voice's own frames: the output with the hold taken out.
        let played = Array(want.samples[..<want.silentFrom]) + Array(want.samples[(resumeAt - d)...])
        let reference = h.reference(fromPlayerFrame: first, count: played.count)
        #expect(close(reference, played))
        #expect(close(played, Array(h.output[d..<(want.silentFrom + d)]) + Array(h.output[resumeAt...])))
        // The ramps are in it (not the voice at full level), and nothing is silenced that was played.
        let mid = want.silentFrom - 200
        #expect(abs(reference[mid]) < abs(x[mid]) * 0.5 && reference[want.silentFrom + 100] != 0)
        // The words heard when he is stopped while held are the words up to the silence.
        #expect(h.q.sync { h.mouth.heardPlayerFrame } != nil)
    }

    /// Stopped while he is held: he is silent already, so nothing fades; what
    /// was held is dropped, and what is said next plays whole, at once, at
    /// full level.
    @Test func aStopWhileHeIsHeldCutsNothingAndTheNextVoiceIsWhole() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 15)
        let x = h.speech(seconds: 3)
        let track = h.say("a", h.buffer(x))
        h.render(quanta: 30)
        let d = try h.delay(track)
        let pauseAt = h.output.count
        h.pause()
        h.render(quanta: 10)
        let silentFrom = fadedByDefinition(x, start: pauseAt - d, total: 720, snap: 240).end
        // Held, the player has rendered past the silence -- frames kept, not
        // played: what has left the speaker is the frame he goes on with.
        let first = Int(try #require(track.firstPlayerFrame))
        #expect(h.q.sync { h.mouth.heardPlayerFrame } == Int64(first + silentFrom))
        let at = h.output.count
        let report = h.stop()
        #expect(report.stopFadeMs == 0 && !h.stopping && !h.playing && !h.paused)
        // Heard: the frames up to the silence, not what the player had rendered past it.
        #expect(try #require(report.heard).heardFrames == silentFrom && track.segments.count == 1)
        let y = h.speech(seconds: 0.5, hz: 311, amplitude: 0.5)
        h.say("b", h.buffer(y))
        h.render(quanta: 60)
        let after = Array(h.output[at...])
        let begins = try #require(after.firstIndex { $0 != 0 })
        #expect(close(after[begins...].prefix(y.count), y))               // whole, from its first sample, untouched
        #expect(after[(begins + y.count)...].allSatisfy { $0 == 0 })      // and nothing of the voice that was held
    }

    /// Stopped while the pause is still fading: the stop's fade goes on from
    /// the level the pause had reached -- no step, and no second fade from the top.
    @Test func aStopWhileThePauseStillFadesGoesOnFromItsLevel() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 0, resumeMs: 15)
        let dc = h.voice(seconds: 2)
        let track = h.say("a", dc)
        h.render(quanta: 30)
        let d = try h.delay(track)
        let before = maxStep(h.output[...])
        let pauseAt = h.output.count
        h.pause()
        h.render(quanta: 1)                                               // 480 of its 720 frames
        let stopAt = h.output.count
        let level = h.output[stopAt - 1] / dc.floatChannelData![0][stopAt - 1 - d]
        #expect(level > 0.2 && level < 0.3)
        let report = h.stop()
        #expect(report.stopFadeMs == 15 && h.stopping)
        h.render(quanta: 10)
        #expect(!h.stopping && !h.playing)
        #expect(maxStep(h.output[...]) <= before + 0.5 * Float.pi / (2 * 720) * 1.01)
        let voice = dc.floatChannelData![0]
        for k in stride(from: 0, to: 720, by: 7) {                        // the stop's fade, from the pause's level
            let want = voice[stopAt + k - d] * jarvis_fade_gain(720, level, 0, Int64(k))
            #expect(abs(h.output[stopAt + k] - want) <= 1e-5, "frame \(k)")
        }
        #expect(h.output[(stopAt + 720)...].allSatisfy { $0 == 0 })
        // The reference is what was played: the pause's ramp, then the stop's from that level.
        let first = Int(try #require(track.firstPlayerFrame))
        let reference = h.reference(fromPlayerFrame: first + (pauseAt - d) - 100, count: 100 + 480 + 720 + 400)
        let got = Array(h.output[(pauseAt - 100)..<(pauseAt + 480 + 720 + 400)])
        #expect(close(reference, got))
    }

    /// The same stop over a fading pause, with the stop's start seen one
    /// poll late: the pause's ramp must not be put on frames that the stop's
    /// fade rendered meanwhile (they would be faded twice in the reference).
    @Test func aRampWhoseStartIsSeenLateIsNotOverlappedByTheOneBefore() throws {
        var late: LateStartSurface?
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 0, resumeMs: 15) { inner in
            let s = LateStartSurface(inner); late = s; return s
        }
        let dc = h.voice(seconds: 2)
        let track = h.say("a", dc)
        h.render(quanta: 30)
        let d = try h.delay(track)
        let pauseAt = h.output.count
        h.pause()
        h.render(quanta: 1)
        _ = h.stop()
        h.q.sync { late!.hideStarts = true }
        h.render(quanta: 1)                                               // rendered, its start not seen yet
        h.q.sync { late!.hideStarts = false }
        h.render(quanta: 10)
        #expect(!h.stopping && !h.playing)
        let first = Int(try #require(track.firstPlayerFrame))
        let reference = h.reference(fromPlayerFrame: first + (pauseAt - d) - 100, count: 100 + 480 + 720 + 400)
        #expect(close(reference, h.output[(pauseAt - 100)..<(pauseAt + 480 + 720 + 400)]))
    }

    /// Told to go on before he had reached silence: the fade turns round
    /// where it is. No frame is lost, there is no step, the reference follows.
    @Test func aResumeBeforeSilenceTurnsTheFadeRound() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 15)
        let x = h.speech(seconds: 3)
        let track = h.say("a", h.buffer(x))
        h.render(quanta: 30)
        let d = try h.delay(track)
        let pauseAt = h.output.count
        h.pause()
        h.render(quanta: 1)
        let resumeAt = h.output.count
        h.resume()
        h.render(quanta: 20)
        let level = jarvis_fade_gain(720, 1, 0, 479)
        var want = x
        for k in 0..<480 { want[pauseAt - d + k] *= jarvis_fade_gain(720, 1, 0, Int64(k)) }
        for j in 0..<720 { want[resumeAt - d + j] *= jarvis_fade_gain(720, level, 1, Int64(j)) }
        #expect(close(h.output[d...], want))                              // every frame, in place: none held, none lost
        #expect(maxStep(h.output[...]) <= maxStep(x[...]) * 1.02 + 0.6 * Float.pi / (2 * 720))
        let first = Int(try #require(track.firstPlayerFrame))
        #expect(close(h.reference(fromPlayerFrame: first, count: h.output.count - d), h.output[d...]))
        #expect(!h.paused && h.audible)
    }

    /// Paused again while he is still coming back, and paused and resumed
    /// in every order the onsets can make: each ramp starts from the level
    /// the last one reached, no frame is lost or played twice, and the
    /// reference is what was played.
    @Test func everyOrderOfPausesAndResumesIsTheEnvelopeItsDefinitionDescribes() throws {
        let scripts: [[(after: Int, pause: Bool)]] = [
            [(30, true), (6, false), (1, true), (6, false)],             // paused again while coming back
            [(30, true), (1, false), (1, true), (1, false)],             // turned round twice before silence
            [(30, true), (3, true), (4, false), (4, false)],             // a pause while paused, a resume while playing
            [(30, true), (0, false)],                                    // resumed in the same quantum
        ]
        for script in scripts {
            let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5, resumeMs: 15)
            let x = h.speech(seconds: 3)
            let track = h.say("a", h.buffer(x))
            var events: [(at: Int, pause: Bool)] = []
            var d: Int?
            for step in script {
                h.render(quanta: step.after)
                if d == nil { d = try h.delay(track) }
                events.append((h.output.count, step.pause))
                if step.pause { h.pause() } else { h.resume() }
            }
            h.render(quanta: 30)
            let lead = try #require(d)
            let want = envelope(x, events: events.map { ($0.at - lead, $0.pause) }, total: 720, snap: 240, comeBack: 720,
                                count: h.output.count - lead)
            #expect(close(h.output[lead...], want.output), "\(script)")
            let first = Int(try #require(track.firstPlayerFrame))
            #expect(close(h.reference(fromPlayerFrame: first, count: want.played.count), want.played), "\(script)")
            #expect(!h.paused && h.audible, "\(script)")
        }
    }

    /// The unit itself, pulled as a host pulls it, for quanta of any size:
    /// while it holds it does not pull; it pulls with its own clock, so the
    /// player upstream sees consecutive frames; frames it held are played
    /// first, and the pull after them carries the host time they are played at.
    @Test func theUnitHoldsItsInputToTheFrameWhateverTheQuantum() throws {
        let patterns: [[Int]] = [[512], [480, 512, 64, 1, 300], [37], [512, 64, 64, 64, 64, 64, 64, 64, 64, 64]]
        for pattern in patterns {
            let unit = try StopFadeUnit(componentDescription: StopFadeUnit.componentDescription)
            let f = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
            try unit.inputBusses[0].setFormat(f)
            try unit.outputBusses[0].setFormat(f)
            unit.maximumFramesToRender = 512
            try unit.allocateRenderResources()
            defer { unit.deallocateRenderResources() }
            let render = unit.renderBlock
            let x: [Float] = (0..<200_000).map { 0.6 * Float(sin(2 * Double.pi * 233 * Double($0 + 1) / 48_000)) }
            let ticks = Double(HostClock.ticks(ofSeconds: 1000)) / 1000 / 48_000
            var pulledFrames = 0, outputFrames = 0, quantum = 0
            var output: [Float] = []
            var clockBroken = false, lateBy: [Double] = [], pullsWhileHeld = 0
            var holding = false
            func run(_ quanta: Int) {
                for _ in 0..<quanta {
                    let n = pattern[quantum % pattern.count]
                    quantum += 1
                    var out = [Float](repeating: 9, count: n)
                    var flags = AudioUnitRenderActionFlags()
                    var stamp = AudioTimeStamp()
                    stamp.mFlags = [.sampleTimeValid, .hostTimeValid]
                    stamp.mSampleTime = Double(outputFrames)
                    stamp.mHostTime = 1_000_000 + UInt64(Double(outputFrames) * ticks)
                    let host = stamp.mHostTime
                    let status: OSStatus = out.withUnsafeMutableBufferPointer { b in
                        var list = AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(
                            mNumberChannels: 1, mDataByteSize: UInt32(n * MemoryLayout<Float>.size), mData: b.baseAddress))
                        return render(&flags, &stamp, AUAudioFrameCount(n), 0, &list) { _, at, count, _, data in
                            if holding { pullsWhileHeld += 1 }
                            if Int(at.pointee.mSampleTime) != pulledFrames { clockBroken = true }
                            if Int(count) < n { lateBy.append((Double(at.pointee.mHostTime) - Double(host)) / ticks - Double(n - Int(count))) }
                            let block = UnsafeMutableAudioBufferListPointer(data)[0].mData!.assumingMemoryBound(to: Float.self)
                            for i in 0..<Int(count) { block[i] = x[pulledFrames + i] }
                            pulledFrames += Int(count)
                            return noErr
                        }
                    }
                    #expect(status == noErr)
                    output += out
                    outputFrames += n
                }
            }
            run(20)
            let pauseAt = outputFrames
            jarvis_stop_fade_hold(unit.fade, 720, 240)
            run(60)
            holding = true                                                // silent by now: it must not pull
            let pulledBefore = pulledFrames
            run(40)
            holding = false
            #expect(pulledFrames == pulledBefore && pullsWhileHeld == 0, "\(pattern)")
            let resumeAt = outputFrames
            jarvis_stop_fade_resume(unit.fade, 480)
            run(120)
            let want = pausedAndResumed(x, pauseAt: pauseAt, total: 720, snap: 240, resumeAt: resumeAt, comeBack: 480,
                                        count: output.count)
            #expect(close(output, want.samples), "\(pattern)")
            #expect(!clockBroken, "\(pattern): the player saw a gap in its clock")
            // A pull that follows held frames is for the frames after them, and says when those are played.
            #expect(lateBy.allSatisfy { abs($0) < 1.5 }, "\(pattern): \(lateBy)")
            // Everything pulled was played or is still to be: what the unit holds is nothing now.
            #expect(pulledFrames == want.silentFrom + (outputFrames - resumeAt), "\(pattern)")
        }
    }

    /// The envelope as the render thread runs it, without an engine: where
    /// each ramp began, the level it began from, when silence was reached.
    @Test func theRenderThreadSaysWhereEachRampBeganAndFromWhatLevel() {
        let fade = UnsafeMutablePointer<jarvis_stop_fade>.allocate(capacity: 1)
        defer { fade.deallocate() }
        jarvis_stop_fade_init(fade)
        var gains = [Float](repeating: 9, count: 480)
        func level(_ a: inout jarvis_atomic_i64) -> Float { jarvis_bits_float(jarvis_atomic_load_acquire(&a)) }
        var block = [Float](repeating: 0.5, count: 480)
        jarvis_stop_fade_hold(fade, 720, 0)
        var plan = jarvis_stop_fade_plan(fade, 480)
        #expect(plan.pull == 480 && plan.carry == 0 && plan.keep == 1 && plan.offset == 0)
        var keptFrom: Int64 = 7
        #expect(jarvis_stop_fade_render(fade, &block, 480, 1000, 5, &gains, &keptFrom) == 1 && keptFrom == -1)
        #expect(jarvis_atomic_load_acquire(&fade.pointee.start_sample) == 1000 && level(&fade.pointee.start_gain) == 1)
        block = [Float](repeating: 0.5, count: 480)
        plan = jarvis_stop_fade_plan(fade, 480)
        _ = jarvis_stop_fade_render(fade, &block, 480, 1480, 6, &gains, &keptFrom)
        #expect(keptFrom == 240 && jarvis_atomic_load_acquire(&fade.pointee.carried) == 720)   // silent: 240 frames are kept
        for _ in 0..<3 {                                                                     // held: nothing is pulled
            plan = jarvis_stop_fade_plan(fade, 480)
            #expect(plan.pull == 0 && plan.carry == 0 && plan.kept == 240)
            block = [Float](repeating: 0.5, count: 480)
            _ = jarvis_stop_fade_render(fade, &block, 480, 1960 - 240, 7, &gains, &keptFrom)
            #expect(block.allSatisfy { $0 == 0 } && keptFrom == -1)
        }
        jarvis_stop_fade_resume(fade, 480)
        plan = jarvis_stop_fade_plan(fade, 480)
        // The kept frames first, then 240 pulled -- at the input time after the last frame pulled.
        #expect(plan.carry == 240 && plan.pull == 240 && plan.offset == 3 * 480)
        block = [Float](repeating: 0.5, count: 480)
        #expect(jarvis_stop_fade_render(fade, &block, 480, 1720, 8, &gains, &keptFrom) == 1)
        #expect(jarvis_atomic_load_acquire(&fade.pointee.in_sample) == 1720 && level(&fade.pointee.in_gain) == 0)
        #expect(block[0] == 0 && block[479] > 0.49)
        plan = jarvis_stop_fade_plan(fade, 480)
        #expect(plan.carry == 0 && plan.pull == 480 && plan.offset == 3 * 480 + 240)            // behind by what was held and kept
        block = [Float](repeating: 0.5, count: 480)
        #expect(jarvis_stop_fade_render(fade, &block, 480, 2200, 9, &gains, &keptFrom) == 0 && block.allSatisfy { $0 == 0.5 })
        // Paused again and resumed before silence: the fade back starts from the level reached.
        jarvis_stop_fade_hold(fade, 720, 0)
        _ = jarvis_stop_fade_plan(fade, 480)
        _ = jarvis_stop_fade_render(fade, &block, 480, 2680, 10, &gains, &keptFrom)
        let reached = block[479] / 0.5
        jarvis_stop_fade_resume(fade, 720)
        _ = jarvis_stop_fade_plan(fade, 480)
        block = [Float](repeating: 0.5, count: 480)
        _ = jarvis_stop_fade_render(fade, &block, 480, 3160, 11, &gains, &keptFrom)
        #expect(abs(level(&fade.pointee.in_gain) - reached) < 1e-6 && abs(block[0] / 0.5 - reached) < 1e-6)
        #expect(jarvis_atomic_load_acquire(&fade.pointee.carried) == -1)                     // that pause never reached silence
        // One curve between two levels: the fade to silence is the Rust core's, and its mirror comes back.
        #expect(jarvis_fade_gain(720, 1, 0, 0) == 1 && jarvis_fade_gain(720, 1, 0, 720) == 0 && jarvis_fade_gain(0, 1, 0, 0) == 0)
        #expect(abs(jarvis_fade_gain(720, 1, 0, 360) - 0.5) < 1e-7 && abs(jarvis_fade_gain(720, 0, 1, 360) - 0.5) < 1e-7)
        for k in stride(from: Int64(0), to: 720, by: 37) {
            #expect(abs(jarvis_fade_gain(720, 1, 0, k) + jarvis_fade_gain(720, 0, 1, k) - 1) < 1e-6)
        }
    }
}
}

extension OneAtATime {
@Suite(.serialized) struct StopFadeMouthTests {
    @Test func aStoppedVoiceFadesToSilenceWhereACutLeavesAStep() throws {
        // The cut, as the daemon always stopped: the voice's level one sample, nothing the next.
        let cut = try FadeHarness(fadeMs: 0)
        cut.say("a", cut.voice(seconds: 1))
        cut.render(quanta: 30)
        let cutAt = cut.output.count
        let cutReport = cut.stop()
        cut.render(quanta: 10)
        #expect(cutReport.stopFadeMs == 0 && !cut.stopping)
        #expect(maxStep(cut.output[(cutAt - 2)...]) >= 0.29)                                  // the pop

        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        let before = maxStep(h.output[...])
        let at = h.output.count
        let report = h.stop()
        // Decided and reported at once -- while the player still plays the fade.
        #expect(report.stopFadeMs == 15 && report.heard != nil && report.stopLatencyMs < 5)
        #expect(h.stopping && h.playing)
        h.render(quanta: 10)
        #expect(!h.stopping && !h.playing)
        let frames = Int(0.015 * h.g.rate)
        let tail = h.output[(at - 1)..<(at + frames)]
        #expect(h.output[at] > 0.29)                                                          // it begins at full level
        #expect(maxStep(tail) <= before + 0.5 * Float.pi / (2 * Float(frames)) + 1e-6)        // no step: only the voice's own
        #expect(zip(tail.dropFirst(), tail.dropFirst(2)).allSatisfy { $1 <= $0 + 0.01 })      // down, never back up
        #expect(h.output[(at + frames)...].allSatisfy { $0 == 0 })                            // then silence, exactly
        #expect(maxStep(h.output[(at - 2)...]) < 0.05)
    }

    @Test func theEchoReferenceIsExactlyWhatWasPlayed() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        // Engine frame -> player frame: what the engine has rendered against where the player says it is.
        let anchor = try #require(h.q.sync { h.mouth.renderAnchor })
        let offset = Int64(h.output.count) - anchor.playerFrame
        let at = h.output.count
        _ = h.stop()
        h.render(quanta: 10)
        let from = at - 960, count = 960 + 2400
        let reference = h.q.sync { h.mouth.reference(fromPlayerFrame: Int64(from) - offset, count: count) }.samples
        let played = Array(h.output[from..<(from + count)])
        #expect(zip(reference, played).allSatisfy { abs($0 - $1) <= 1e-6 })
        // What was scheduled beyond the fade was never played, and the reference no longer says it was.
        #expect(played[(960 + 720)...].allSatisfy { $0 == 0 } && reference[(960 + 720)...].allSatisfy { $0 == 0 })
        #expect(reference[960] > 0.29 && reference[960 + 700] > 0 && reference[960 + 700] < 0.01)
        // And the heard position maps silence from where the fade ended.
        let silent = h.q.sync { h.mouth.heardPlayerFrame(atHostTime: h.host) }
        #expect(silent == nil)
    }

    /// The stop's wall-clock deadline is for an engine that renders no more.
    /// An engine still rendering the fade is judged by its own time: a thread
    /// paused past the wall deadline (what a loaded machine does to a test)
    /// must not cut the fade short (2026-11-26: the echo reference test,
    /// under load).
    @Test func aFadeTheEngineIsRenderingIsNotCutShortByTheWallClock() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        let anchor = try #require(h.q.sync { h.mouth.renderAnchor })
        let offset = Int64(h.output.count) - anchor.playerFrame
        let at = h.output.count
        _ = h.stop()
        Thread.sleep(forTimeInterval: 0.5)                     // the scenario: this thread was not run for a while
        h.render(quanta: 10)
        let from = at - 960, count = 960 + 2400
        let reference = h.q.sync { h.mouth.reference(fromPlayerFrame: Int64(from) - offset, count: count) }.samples
        let played = Array(h.output[from..<(from + count)])
        #expect(zip(reference, played).allSatisfy { abs($0 - $1) <= 1e-6 })
        #expect(reference[960] > 0.29 && reference[960 + 700] > 0 && reference[960 + 700] < 0.01)   // faded, not cut
        #expect(!h.stopping)
    }

    /// An engine that goes on rendering but never reports its fade done is
    /// still stopped at the deadline -- measured on its own render time.
    @Test func anEngineThatRendersButNeverReportsItsFadeIsStoppedOnItsOwnTime() throws {
        var late: LateStartSurface?
        let h = try FadeHarness { inner in let s = LateStartSurface(inner); late = s; return s }
        h.say("a", h.voice(seconds: 2))
        h.render(quanta: 30)
        h.q.sync { late!.hideStarts = true }                   // the fade's outcome is never seen
        _ = h.stop()
        h.render(quanta: 5)
        #expect(h.stopping)                                    // inside the deadline: still stopping
        h.render(quanta: 100)                                  // 1 s of render time: well past it
        #expect(!h.stopping && !h.playing)
    }

    /// A stop that takes a soft pause's fade over, on a thread then paused:
    /// the pause's silence is stamped from the wall, so only the engine's own
    /// renders are its clock -- the fade goes on, it is not cut.
    @Test func aStopOverAPausingVoiceIsJudgedByTheEnginesRendersAlone() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 0, resumeMs: 15)
        h.say("a", h.voice(seconds: 2))
        h.render(quanta: 30)
        h.pause()
        h.render(quanta: 1)                                    // the pause fading
        let at = h.output.count
        _ = h.stop()
        Thread.sleep(forTimeInterval: 0.5)                     // the scenario: this thread was not run for a while
        h.render(quanta: 20)
        #expect(maxStep(h.output[at...]) < 0.05)               // faded on, never cut
        #expect(!h.stopping)
    }

    /// Paused (its silence anchored from the wall), resumed, and stopped
    /// before the engine rendered again, on a thread then paused: the voice
    /// was at the foot of its resume, and the stop ends it quietly -- no step.
    @Test func aStopRightAfterAResumeEndsQuietly() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 0, resumeMs: 15)
        h.say("a", h.voice(seconds: 3))
        h.render(quanta: 30)
        h.pause()
        Thread.sleep(forTimeInterval: 0.5)                     // the wall runs ahead of the engine...
        h.render(quanta: 10)                                   // ...so the pause's silence is anchored on the wall
        h.resume()
        let at = h.output.count
        _ = h.stop()                                           // before the engine has rendered again
        Thread.sleep(forTimeInterval: 0.5)                     // the scenario: this thread was not run for a while
        h.render(quanta: 20)
        #expect(maxStep(h.output[at...]) < 0.05)               // faded, never cut
        #expect(!h.stopping)
    }

    @Test func whatIsSaidNextWaitsForTheFadeAndThenPlaysWhole() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        let at = h.output.count
        let report = h.stop()
        #expect(report.droppedQueued.isEmpty)
        let next = h.say("b", h.voice(seconds: 0.2, level: -0.3, ripple: 0.05))               // told to speak at once
        #expect(next.segments.isEmpty && h.stopping)                                           // not on the player yet
        h.render(quanta: 40)
        #expect(next.segments.count == 1 && !h.stopping)
        let after = h.output[(at + 720)...]
        let begins = try #require(after.firstIndex { $0 != 0 })
        #expect(after[begins] < -0.2)                                                          // "b", not a remnant of "a"
        #expect(after[begins...].prefix(Int(0.2 * h.g.rate)).allSatisfy { $0 < -0.2 })         // every frame of it, once
        #expect(h.output[(at + 720)..<begins].allSatisfy { $0 == 0 })
    }

    @Test func aPausedVoiceAndASilentPlayerAreCutAsBefore() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        h.q.sync { h.mouth.pause() }
        h.render(quanta: 5)
        #expect(h.stop().stopFadeMs == 0 && !h.stopping && !h.playing)                         // already silent
        #expect(h.stop().stopFadeMs == 0)                                                      // nothing to stop
        let reason = h.q.sync { h.mouth.stopFadeUnavailable }
        #expect(reason.isEmpty)                                                                // it fades when there is a voice
        let off = try FadeHarness(fadeMs: 0)
        #expect(off.q.sync { off.mouth.stopFadeUnavailable } == "the stop fade is set to 0")
    }

    /// A paused player answers "silence" without writing a sample: the unit
    /// between it and the mixer must play silence, not its last block again
    /// (which the room would hear as Daniel still speaking, 2026-11-16).
    @Test func aPausedVoiceIsSilentAtTheSpeakerAndGoesOnWhereItPaused() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        h.q.sync { h.mouth.pause() }
        let pausedAt = h.output.count
        h.render(quanta: 20)
        #expect(h.output[(pausedAt + h.g.quantum)...].allSatisfy { $0 == 0 })                 // within a quantum: nothing
        let resumedAt = h.output.count
        h.q.sync { h.mouth.resume() }
        h.render(quanta: 20)
        #expect(h.output[(resumedAt + 2 * h.g.quantum)...].allSatisfy { $0 > 0.29 })          // his voice again, every frame
        // And a stop after that still fades.
        #expect(h.stop().stopFadeMs == 15)
        h.render(quanta: 10)
        #expect(!h.stopping && h.output.suffix(960).allSatisfy { $0 == 0 })
    }

    /// A player with nothing left to play answers "silence" without writing a
    /// sample. The unit between it and the mixer must then play silence -- not
    /// the last block it held, over and over, which the room hears as Daniel
    /// never having stopped (it broke the double-talk tests, 2026-11-16).
    @Test func whenTheVoiceHasPlayedOutTheSpeakerIsSilent() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 0.2))
        h.render(quanta: 100)                                    // 1 s: the 0.2 s of voice, then nothing
        let voiced = try #require(h.output.lastIndex { $0 != 0 })
        #expect(voiced < Int(0.2 * h.g.rate) + 4 * h.g.quantum)  // nothing after the voice ended
        #expect(h.output.filter { $0 != 0 }.count == Int(0.2 * h.g.rate))        // every frame of it, once
        // The same after a second utterance, and after a stop.
        h.say("b", h.voice(seconds: 0.1))
        h.render(quanta: 60)
        #expect(h.output.filter { $0 != 0 }.count == Int(0.3 * h.g.rate) && h.output.suffix(4800).allSatisfy { $0 == 0 })
    }

    @Test func aStopDuringAStopAndAStopForAnEngineGoingAwayEndAtOnce() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        _ = h.stop()
        let next = h.say("b", h.voice(seconds: 0.5))
        let second = h.stop()                                   // "b" is stopped before it was heard
        #expect(second.heard?.requestId == "b" && h.q.sync { h.mouth.currentRequestId } == nil)
        h.render(quanta: 20)
        #expect(!h.stopping && !h.playing && next.segments.count == 1)
        #expect(h.output.suffix(960).allSatisfy { $0 == 0 })
        // Shutdown, a lost device: the engine goes with it -- a cut, nothing left pending.
        h.say("c", h.voice(seconds: 1))
        h.render(quanta: 30)
        let last = h.q.sync { h.mouth.stop(reason: "shutdown", requestedAt: HostClock.now, fade: false) }
        #expect(last.stopFadeMs == 0 && !h.stopping && !h.playing)
    }

    @Test func anEngineThatRendersNoMoreStillStopsAtTheDeadline() throws {
        let h = try FadeHarness()
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        _ = h.stop()
        let next = h.say("b", h.voice(seconds: 0.2))
        #expect(h.stopping)
        h.q.sync { h.mouth.poll() }
        #expect(h.stopping)                                      // not yet: the fade has not been rendered
        Thread.sleep(forTimeInterval: 0.2)                       // fade + output latency + four scheduling leads
        h.q.sync { h.mouth.poll() }
        #expect(!h.stopping && next.segments.count == 1)         // the player was stopped, and "b" scheduled
    }

    @MainActor
    @Test func danielStopsMidSentenceWithoutAStep() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
        let h = try FadeHarness()
        let text = "Good evening, sir. The quarterly figures are ready for your review."
        let m = h.mouth, q = h.q
        let track = q.sync { m.enqueue(requestId: "d", text: text) }
        for await piece in renderer.render(text) {
            switch piece {
            case .format(let f): q.sync { try? m.add(format: f, to: track) }
            case .buffer(let b, let at): q.sync { m.add(buffer: b, to: track, renderedAt: at) }
            case .word(let w): q.sync { m.add(word: w, to: track) }
            case .done: q.sync { m.finishRender(track) }
            case .failed: break
            }
        }
        #expect(q.sync { m.stopFadeUnavailable }.isEmpty)        // Daniel's own format goes through the fade
        h.render(quanta: 120)                                    // 1.2 s in
        let at = h.output.count
        let own = maxStep(h.output[(at - 4800)...])              // the speech's own steps, over the last 100 ms
        let report = h.stop()
        let heard = try #require(report.heard)
        #expect(report.stopFadeMs == 15 && !heard.heardText.isEmpty && text.hasPrefix(heard.heardText))
        h.render(quanta: 20)
        #expect(!h.stopping && !h.playing)
        #expect(maxStep(h.output[(at - 1)...]) <= own * 1.05 + 1e-4)             // the stop added no step of its own
        // 15 ms at the voice's rate, the mixer's converter, one quantum: then silence, exactly.
        #expect(h.output[(at + 720 + 2 * h.g.quantum)...].allSatisfy { $0 == 0 })
        #expect(h.output[at..<(at + 240)].contains { abs($0) > 1e-4 })           // still his voice as it begins to fade
    }

    /// Daniel paused is silent at the speaker, and goes on when resumed, with
    /// the unit in his path as without it.
    @MainActor
    @Test func danielPausedIsSilentAtTheSpeakerAndGoesOn() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
        let h = try FadeHarness()
        let m = h.mouth, q = h.q
        let text = "One two three four five six seven eight nine ten eleven twelve."
        let track = q.sync { m.enqueue(requestId: "p", text: text) }
        for await piece in renderer.render(text) {
            switch piece {
            case .format(let f): q.sync { try? m.add(format: f, to: track) }
            case .buffer(let b, let at): q.sync { m.add(buffer: b, to: track, renderedAt: at) }
            case .word(let w): q.sync { m.add(word: w, to: track) }
            case .done: q.sync { m.finishRender(track) }
            case .failed: break
            }
        }
        h.render(quanta: 80)
        q.sync { m.pause() }
        let pausedAt = h.output.count
        h.render(quanta: 60)                                     // 0.6 s paused
        #expect(h.output[(pausedAt + 2 * h.g.quantum)...].allSatisfy { $0 == 0 })
        let resumedAt = h.output.count
        q.sync { m.resume() }
        h.render(quanta: 60)
        #expect(h.output[resumedAt...].contains { abs($0) > 1e-3 })               // he goes on
    }

    /// The unit in a REAL-TIME engine on this Mac's output device, muted --
    /// the render thread the offline engine does not have. Opt-in
    /// (`JARVISKIT_REALTIME_AUDIO_TESTS=1`): it opens the output device.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JARVISKIT_REALTIME_AUDIO_TESTS"] == "1"))
    func inARealTimeEngineTheFadeIsRenderedAndReported() throws {
        let q = DispatchQueue(label: "test.fade.realtime")
        let engine = AVAudioEngine()
        engine.mainMixerNode.outputVolume = 0                    // nothing is heard
        let surface = EnginePlaybackSurface(engine: engine)
        let mouth = Mouth(surface: surface, queue: q, referenceTailSeconds: 0.5,
                          stopFadeSeconds: 0.015, stopFadeSnapSeconds: 0.005)
        let rate = 22_050.0                                      // Daniel's own rate: the mixer converts
        let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)!
        let n = Int(2 * rate)
        let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(n))!
        buffer.frameLength = AVAudioFrameCount(n)
        for i in 0..<n { buffer.floatChannelData![0][i] = 0.4 + 0.1 * Float(sin(2 * Double.pi * 180 * Double(i) / rate)) }
        try q.sync {
            let t = mouth.enqueue(requestId: "rt", text: "real time")
            try mouth.add(format: format, to: t)
            engine.prepare()
            try engine.start()
            mouth.add(buffer: buffer, to: t)
            mouth.finishRender(t)
        }
        defer { q.sync { engine.stop() } }
        func pollFor(_ seconds: Double, until done: () -> Bool) {
            let end = Date().addingTimeInterval(seconds)
            while Date() < end, !done() { q.sync { mouth.poll() }; Thread.sleep(forTimeInterval: 0.005) }
        }
        pollFor(0.4) { false }
        #expect(q.sync { mouth.isAudible && mouth.stopFadeUnavailable.isEmpty })
        let heardAt = try #require(q.sync { mouth.heardPlayerFrame })
        let report = q.sync { mouth.stop(reason: "barge_in", requestedAt: HostClock.now) }
        #expect(report.stopFadeMs == 15 && q.sync { mouth.isStopping })
        let began = Date()
        pollFor(1.0) { q.sync { !mouth.isStopping } }
        let took = Date().timeIntervalSince(began)
        #expect(q.sync { !mouth.isStopping && !surface.isPlaying })
        // Finished because the fade was rendered and left the speaker -- well
        // inside the deadline -- and the reference says so: after the stop it
        // holds a fraction of a second of fading voice, not the 1.6 s that was scheduled.
        let after = q.sync { mouth.reference(fromPlayerFrame: heardAt, count: Int(1.5 * rate)) }.samples
        let voiced = after.filter { $0 != 0 }.count
        #expect(voiced > 0 && Double(voiced) / rate < 0.25, "\(voiced) frames of voice after the stop; took \(took)s")
        #expect(after.suffix(Int(rate)).allSatisfy { $0 == 0 })
    }
}
}

extension OneAtATime {
/// What had silenced Daniel when a stop came is reported with the stop, and
/// every figure the report carries reaches the voice loop (2026-11-17: the
/// encoder left `stop_fade_ms` out, so a stop over a soft pause that had
/// already faded him out was logged "the voice was cut").
@Suite(.serialized) struct StopReportTests {
    @Test func aPlayingVoiceIsFadedByTheStop() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5)
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        let r = h.stop()
        #expect(r.silencedBy == .stopFade && r.stopFadeMs == 15 && r.pauseFadeMs == 0)
    }

    @Test func aSoftPauseThatHadFadedHimOutIsWhatSilencedHim() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5)
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        #expect(h.pause() == 15)
        h.render(quanta: 10)                                    // the pause's fade has left the speaker
        let r = h.stop()
        #expect(r.silencedBy == .pauseFade && r.stopFadeMs == 0 && r.pauseFadeMs == 15)
    }

    @Test func aStopDuringAPausesFadeTakesItOver() throws {
        let h = try FadeHarness(pauseMs: 15, pauseSnapMs: 5)
        h.say("a", h.voice(seconds: 1))
        h.render(quanta: 30)
        #expect(h.pause() == 15)                                // no quantum rendered: still fading
        let r = h.stop()
        #expect(r.silencedBy == .pauseFadeThenStopFade && r.stopFadeMs == 15 && r.pauseFadeMs == 15)
    }

    @Test func cutsAndSilenceAreSaidAsWhatTheyWere() throws {
        let cutPause = try FadeHarness()                        // the player's own pause: a cut
        cutPause.say("a", cutPause.voice(seconds: 1))
        cutPause.render(quanta: 30)
        #expect(cutPause.pause() == 0)
        #expect(cutPause.stop().silencedBy == .pauseCut)

        let noFade = try FadeHarness(fadeMs: 0)
        noFade.say("a", noFade.voice(seconds: 1))
        noFade.render(quanta: 30)
        let cut = noFade.stop()
        #expect(cut.silencedBy == .cut && cut.stopFadeMs == 0)

        let idle = try FadeHarness()
        #expect(idle.stop().silencedBy == .nothingPlaying)
    }

    @Test func theDaemonSendsEveryFigureTheReportCarries() throws {
        let report = StopReport(heard: nil, reason: "barge_in", stopLatencyMs: 1, outputLatencyMs: 2,
                                droppedQueued: ["b"], stopFadeMs: 0, silencedBy: .pauseFade, pauseFadeMs: 15)
        let coded = try JSONSerialization.jsonObject(with: JSONEncoder().encode(report)) as! [String: Any]
        let sent = AudioDaemon.encode(report)
        for key in coded.keys where key != "heard" {            // `heard` is sent as its own fields
            #expect(sent[key] != nil, "the daemon leaves out \(key)")
        }
        #expect(sent["stop_fade_ms"] as? Double == 0 && sent["pause_fade_ms"] as? Double == 15)
        #expect(sent["silenced_by"] as? String == "pause_fade")
    }
}
}
