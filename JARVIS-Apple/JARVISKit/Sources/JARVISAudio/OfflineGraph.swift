//  OfflineGraph.swift
//  JARVISAudio
//
//  The same graph with no hardware: an AVAudioEngine in OFFLINE manual
//  rendering mode, pumped at real-time pace by a timer, with a SIMULATED room.
//
//  Used by the tests and by `jarvis-audiod run --offline` (the end-to-end
//  harness the Python receiver's tests drive). Nothing reaches a speaker and
//  no microphone is opened. Daniel is rendered by the real synthesizer into the
//  real player node; what the engine renders is fed back as the room's echo:
//
//      raw tap       = user(t) + g · output(t − d)      (what a mic hears)
//      processed tap = user(t) + gp · output(t − d)     (gp = 0: a perfect canceller)
//
//  so the echo-contamination measure, the word tracking and the stop path are
//  exercised on Daniel's actual speech, with known ground truth.

@preconcurrency import AVFoundation
import Foundation

/// A synthetic "user" for the simulated room.
public protocol RoomVoice: Sendable {
    /// Fill `count` samples of the user's voice starting at absolute frame `frame`.
    func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double)
}

public struct SilentRoom: RoomVoice {
    public init() {}
    public func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
        dst.update(repeating: 0, count: count)
    }
}

/// A voiced burst: a 140 Hz harmonic series under a 4 Hz syllable envelope,
/// between two absolute frames. Speech-like in the ways the pipeline cares
/// about (energy onset, voicing, gaps), and independent of Daniel.
public struct BurstVoice: RoomVoice {
    public var startFrame: Int64
    public var endFrame: Int64
    public var amplitude: Float
    public init(startFrame: Int64, endFrame: Int64, amplitude: Float) {
        self.startFrame = startFrame; self.endFrame = endFrame; self.amplitude = amplitude
    }
    public func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
        for i in 0..<count {
            let f = frame + Int64(i)
            guard f >= startFrame && f < endFrame else { dst[i] = 0; continue }
            let t = Double(f - startFrame) / rate
            let env = 0.55 + 0.45 * sin(2 * .pi * 4 * t)
            var v = 0.0
            for h in 1...5 { v += sin(2 * .pi * 140 * Double(h) * t + Double(h)) / Double(h) }
            dst[i] = amplitude * Float(env * v / 2.3)
        }
    }
}

public final class OfflineGraph: @unchecked Sendable {
    // @unchecked: confined to the audio-control queue.
    public let engine = AVAudioEngine()
    public let playback: EnginePlaybackSurface
    public let processed: CaptureSink
    /// Replaced by `restartRaw`, as the live graph's is.
    public private(set) var raw: CaptureSink
    public let rate: Double
    private let ringSeconds: Double
    public let quantum: Int
    public var echoGain: Float
    /// Residual echo the simulated canceller leaves on the processed tap
    /// (0: perfect). Real cancellers leave some; the double-talk tests set it.
    public var processedEchoGain: Float = 0
    /// The simulated canceller's NON-LINEAR residue on the processed tap
    /// (0: none): Daniel's rectified echo, which follows his envelope but
    /// which his reference does not linearly explain — what a real canceller
    /// leaks when it mis-adjusts. The raw tap (the room) does not have it.
    public var processedResidueGain: Float = 0
    /// Quanta the raw tap's deliveries trail the processed tap's by (0: in
    /// step, which is what a single offline render gives).
    public var rawLagQuanta: Int = 0
    /// The raw tap delivers nothing further (a stalled second client).
    public var rawStalled: Bool = false
    /// Frames the voice-processing unit delays the PROCESSED tap's audio by
    /// (0: none, which is what a single offline render gives): the same
    /// instant reaches the raw tap this much earlier, as VPIO's does.
    public var processedDelayFrames: Int = 0 {
        didSet { processedLine = [Float](repeating: 0, count: max(0, processedDelayFrames) + quantum); processedHead = 0 }
    }
    private var processedLine: [Float] = []
    private var processedHead = 0
    private var rawBacklog: [([Float], UInt64)] = []
    public let echoDelayFrames: Int
    public var voice: RoomVoice
    /// What the engine rendered this quantum (Daniel, as he leaves the mixer),
    /// for whoever measures it. Called on the control queue.
    public var onOutput: ((UnsafeBufferPointer<Float>) -> Void)?
    private let out: AVAudioPCMBuffer
    private var echoLine: [Float]
    private var echoHead = 0
    private var frame: Int64 = 0
    /// Raw audio rendered and not yet delivered (`slipRaw`).
    private var rawQueue: [Float] = []
    private var timer: DispatchSourceTimer?
    private let queue: DispatchQueue
    private var scratchUser: [Float]
    private var scratchRaw: [Float]
    private var scratchProcessed: [Float]

    public init(queue: DispatchQueue, rate: Double = 48_000, quantum: Int = 480, ringSeconds: Double = 30,
                echoGain: Float = 0.5, echoDelayMs: Double = 12, voice: RoomVoice = SilentRoom()) throws {
        self.queue = queue
        self.rate = rate
        self.quantum = quantum
        self.ringSeconds = ringSeconds
        self.echoGain = echoGain
        self.voice = voice
        echoDelayFrames = max(1, Int(echoDelayMs / 1000 * rate))
        let fmt = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)!
        try engine.enableManualRenderingMode(.offline, format: fmt, maximumFrameCount: AVAudioFrameCount(quantum))
        playback = EnginePlaybackSurface(engine: engine)
        out = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(quantum))!
        echoLine = [Float](repeating: 0, count: echoDelayFrames + quantum)
        processed = CaptureSink(ring: CaptureRing(seconds: ringSeconds, sampleRate: rate, maxCallbackFrames: quantum))
        raw = CaptureSink(ring: CaptureRing(seconds: ringSeconds, sampleRate: rate, maxCallbackFrames: quantum))
        scratchUser = [Float](repeating: 0, count: quantum)
        scratchRaw = [Float](repeating: 0, count: quantum)
        scratchProcessed = [Float](repeating: 0, count: quantum)
        // The same explicit mixer → output link as the live graph (AudioGraph.connectMixerToOutput).
        try AudioGraph.connectMixerToOutput(engine)
        try engine.start()
    }

    /// Render one quantum: Daniel out, the room's echo and the user in.
    public func renderQuantum(hostTime: UInt64 = HostClock.now) {
        dispatchPrecondition(condition: .onQueue(queue))
        playback.hostTimeOverride = hostTime
        _ = try? engine.renderOffline(AVAudioFrameCount(quantum), to: out)
        let n = Int(out.frameLength)
        let o = out.floatChannelData![0]
        onOutput?(UnsafeBufferPointer(start: o, count: n))
        scratchUser.withUnsafeMutableBufferPointer { voice.fill($0.baseAddress!, frame: frame, count: n, rate: rate) }
        let line = echoLine.count
        for i in 0..<n {
            // The echo heard now is what left the speaker `echoDelayFrames` ago.
            let readIdx = (echoHead + i) % line
            let echo = echoLine[readIdx]
            echoLine[(echoHead + i + echoDelayFrames) % line] = o[i]
            scratchRaw[i] = scratchUser[i] + echoGain * echo
            scratchProcessed[i] = scratchUser[i] + processedEchoGain * echo + processedResidueGain * abs(echo)
        }
        echoHead = (echoHead + n) % line
        if processedDelayFrames > 0 {
            let pl = processedLine.count
            for i in 0..<n {
                processedLine[(processedHead + i + processedDelayFrames) % pl] = scratchProcessed[i]
                scratchProcessed[i] = processedLine[(processedHead + i) % pl]
            }
            processedHead = (processedHead + n) % pl
        }
        processed.ring.noteDelivery(frames: n)
        scratchProcessed.withUnsafeBufferPointer { processed.ring.write($0.baseAddress!, count: n, hostTime: hostTime) }
        // The raw tap is a second HAL client: on hardware its callbacks run on
        // their own schedule and can trail the processed tap's. A test
        // reproduces that by holding raw deliveries back (`rawLagQuanta`), or
        // stops them (`rawStalled`).
        rawQueue += scratchRaw.prefix(n)
        let block = Array(rawQueue.prefix(n))
        rawQueue.removeFirst(n)
        if !rawStalled { rawBacklog.append((block, hostTime)) }
        while rawBacklog.count > max(0, rawLagQuanta) {
            let (block, t) = rawBacklog.removeFirst()
            raw.ring.noteDelivery(frames: block.count)
            block.withUnsafeBufferPointer { raw.ring.write($0.baseAddress!, count: block.count, hostTime: t) }
        }
        frame += Int64(n)
    }

    /// The offline twin of `AudioGraph.restartRaw`: a fresh raw client (new
    /// ring, armed) that delivers from the next quantum on. Control queue only.
    @discardableResult
    public func restartRaw() -> CaptureSink {
        dispatchPrecondition(condition: .onQueue(queue))
        rawBacklog.removeAll()
        rawQueue.removeAll()
        rawStalled = false
        raw = CaptureSink(ring: CaptureRing(seconds: ringSeconds, sampleRate: rate, maxCallbackFrames: quantum))
        raw.ring.arm()
        return raw
    }

    /// The raw feed falls `frames` further behind: its audio waits that much
    /// longer, and is stamped with the time it comes out. What the operator's
    /// Mac did in steps of 3,072 (2026-12-27).
    public func slipRaw(frames: Int) {
        dispatchPrecondition(condition: .onQueue(queue))
        rawQueue = [Float](repeating: 0, count: frames) + rawQueue
    }

    /// The absolute frame the next quantum starts at.
    public var currentFrame: Int64 { frame }

    /// Pump at real-time pace on the control queue (the `--offline` daemon).
    public func startPump() {
        let t = DispatchSource.makeTimerSource(queue: queue)
        let period = Double(quantum) / rate
        t.schedule(deadline: .now(), repeating: period, leeway: .milliseconds(1))
        t.setEventHandler { [weak self] in self?.renderQuantum() }
        t.resume()
        timer = t
    }

    public func stopPump() {
        timer?.cancel()
        timer = nil
        engine.stop()
    }
}
