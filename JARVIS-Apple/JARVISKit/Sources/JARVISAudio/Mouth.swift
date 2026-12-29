//  Mouth.swift
//  JARVISAudio
//
//  Daniel's playback on the shared engine, word tracking against the player's
//  own sample clock, and the stop path.
//
//  WORD TRACKING
//  -------------
//  Markers arrive when a word is RENDERED, often a second or more before it is
//  heard. So each rendered buffer is scheduled at an EXPLICIT player sample
//  time, and the utterance remembers where every one of its frames landed on
//  the player's timeline (`UtteranceTrack.segments`). At any moment
//
//      heard frame = playerTime(forNodeTime: lastRenderTime) − output latency
//
//  (the output latency — device + presentation — is the time between the
//  engine rendering a frame and it leaving the speaker), and mapping that back
//  through the segments gives the utterance frame HEARD; the last word mark at
//  or before it is the word in progress. A buffer scheduled while the player is
//  starved lands at now+lead, not at the end of the last one, and the gap is in
//  the segments — so starvation cannot skew the mapping.
//
//  STOP
//  ----
//  Every mutation runs on ONE serial queue, the audio-control queue
//  (AVAudioEngine is not thread-safe). A stop is one block on that queue: read
//  the heard position, `player.stop()`, cancel the synthesizer, report. Its
//  latency (enqueue → player stopped) is measured and reported with the
//  barge-in; the acoustic tail after that is the output latency, reported
//  beside it.
//
//  A stop of a voice that is playing is a FADE, not a cut (`StopFade.swift`):
//  cutting the player leaves a step from the signal's value to zero, heard as
//  a pop. The stop is still decided, measured and reported at once -- what was
//  heard is what had left the speaker when it was asked for, the tracks are
//  retired, the next utterance may be enqueued -- but the player itself is
//  stopped only once the fade has reached silence AND left the speaker (a
//  render quantum or two later: `poll()`). Until then buffers of the next
//  utterance wait (`afterStop`), and Daniel's reference keeps what was really
//  played: the faded samples, then silence -- so the echo the microphone hears
//  of that tail is explained, and "clean from" begins after it.
//
//  PAUSE
//  -----
//  A barge-in that still waits for the backend's fast speaker match PAUSES
//  (reversible: the timeline is kept), then commits a stop or resumes.
//  Interrupting is cheap to undo; stopping a sentence is not.
//
//  A pause of a voice that is playing is a fade too, and so is going on after
//  it -- through the same stage as a stop (`StopFade.swift`), which HOLDS the
//  playhead itself: the voice fades to silence (ending on a zero crossing),
//  the player is not pulled while it is held, and on resume it fades back in
//  from the frame after the last one played. Not one frame is lost or played
//  twice. Daniel's reference follows both ramps (`settleRamps`): it holds what
//  left the speaker, and the anchor history says from which host time he was
//  silent. A surface that cannot hold (or a fade length of 0) pauses its
//  player as it always did.

@preconcurrency import AVFoundation
import Foundation
import JARVISAudioRT

// MARK: - Playback surface

/// What the mouth needs from an engine. All calls on the audio-control queue.
public protocol PlaybackSurface: AnyObject {
    /// Connect the player for this PCM format (reconnects when it changes).
    func prepare(format: AVAudioFormat) throws
    func schedule(_ buffer: AVAudioPCMBuffer, atPlayerFrame frame: Int64)
    func play()
    func pause()
    func stop()
    var isPlaying: Bool { get }
    /// Player frames rendered so far (player timeline), or nil before play.
    var renderedPlayerFrame: Int64? { get }
    /// (host time, player frame) of the most recent render, for mapping the
    /// player's timeline to the capture rings' host clock.
    var renderAnchor: (hostTime: UInt64, playerFrame: Int64)? { get }
    /// Seconds between rendering a frame and it leaving the speaker.
    var outputLatency: Double { get }
    /// Frames ahead of the render position a buffer must land to be played whole.
    var schedulingLeadFrames: Int64 { get }
    /// Begin fading what is playing to silence over `frames` frames (ending
    /// early on a zero crossing inside the last `snap`), from the next frame
    /// rendered. False when this surface cannot fade: the caller cuts.
    func beginFade(frames: Int, snap: Int) -> Bool
    /// Once the fade has reached silence: the player frame it began at and how
    /// many frames carried signal. nil while it is still fading (or never began).
    var fadeOutcome: (startPlayerFrame: Int64, frames: Int)? { get }
    /// The fade is over: audio passes through again.
    func endFade()
    /// Why this surface stops with a cut ("" when it fades).
    var fadeUnavailable: String { get }
    /// The fade to silence as far as it is known while it runs: the player
    /// frame it began at and the level it began from (1 unless it took over
    /// from a fade in). nil until its first frame has been rendered.
    var fadeBegun: (startPlayerFrame: Int64, from: Float)? { get }
    /// Begin fading what is playing to silence as `beginFade` does, and HOLD
    /// the playhead where silence is reached: nothing is rendered from the
    /// player until `endHold`, and no frame of it is lost. False when this
    /// surface cannot hold: the caller pauses its player.
    func beginHold(frames: Int, snap: Int) -> Bool
    /// Go on from the held playhead, fading in over `frames` (before silence
    /// was reached: the fade turns round where it is).
    func endHold(frames: Int)
    /// The fade back in: the player frame it began at and the level it began
    /// from (0 from a hold). nil until its first frame has been rendered.
    var holdEnded: (startPlayerFrame: Int64, from: Float)? { get }
}

public extension PlaybackSurface {
    func beginFade(frames: Int, snap: Int) -> Bool { false }
    var fadeOutcome: (startPlayerFrame: Int64, frames: Int)? { nil }
    func endFade() {}
    var fadeUnavailable: String { "this surface has no fade" }
    var fadeBegun: (startPlayerFrame: Int64, from: Float)? { nil }
    func beginHold(frames: Int, snap: Int) -> Bool { false }
    func endHold(frames: Int) {}
    var holdEnded: (startPlayerFrame: Int64, from: Float)? { nil }
}

/// The surface over a real AVAudioEngine (realtime or manual rendering).
public final class EnginePlaybackSurface: PlaybackSurface, @unchecked Sendable {
    // @unchecked: touched only on the audio-control queue.
    public let engine: AVAudioEngine
    public let player = AVAudioPlayerNode()
    private var format: AVAudioFormat?
    /// Offline rendering has no host clock: the pump supplies the host time of
    /// the quantum it is rendering, so the player's timeline still maps onto
    /// the capture rings'.
    public var hostTimeOverride: UInt64?

    public init(engine: AVAudioEngine) {
        self.engine = engine
        engine.attach(player)
    }

    /// The gain stage Daniel is rendered through (`StopFade.swift`), made with
    /// the first connection; nil when this process cannot make it.
    private var fade: StopFadeStage?
    private var fadeTried = false
    /// The player is connected through the fade (its format is one it renders).
    private var fadeInPath = false

    public func prepare(format f: AVAudioFormat) throws {
        if let format, format == f { return }
        if !fadeTried {
            fadeTried = true
            fade = StopFadeStage()
            if let fade { engine.attach(fade.node) }
        }
        engine.disconnectNodeOutput(player)
        if let fade { engine.disconnectNodeOutput(fade.node) }
        if let fade, StopFadeUnit.supports(f) {
            // player -> fade -> mixer: the fade sees exactly the frames the
            // player renders, at the player's own rate and sample times.
            engine.connect(player, to: fade.node, format: f)
            engine.connect(fade.node, to: engine.mainMixerNode, format: f)
            fadeInPath = true
        } else {
            engine.connect(player, to: engine.mainMixerNode, format: f)
            fadeInPath = false
        }
        format = f
    }

    public var fadeUnavailable: String {
        if fadeInPath { return "" }
        if !fadeTried { return "nothing has been played yet" }
        return fade == nil ? "the fade unit could not be made in this process"
                           : "the voice's audio format is not one the fade renders"
    }

    public func beginFade(frames: Int, snap: Int) -> Bool {
        guard fadeInPath, let fade, frames > 0, player.isPlaying else { return false }
        fade.arm(frames: frames, snap: snap)
        return true
    }

    /// The player frame of a sample time the fade stage reports (the stage
    /// counts in the clock it pulls the player with: the player's node time).
    private func playerFrame(ofNodeSample sample: Int64) -> Int64? {
        guard fadeInPath, let rate = format?.sampleRate, player.isPlaying,
              let at = player.playerTime(forNodeTime: AVAudioTime(sampleTime: sample, atRate: rate)),
              at.isSampleTimeValid else { return nil }
        return at.sampleTime
    }

    public var fadeOutcome: (startPlayerFrame: Int64, frames: Int)? {
        guard let o = fade?.outcome, let start = playerFrame(ofNodeSample: o.startSample) else { return nil }
        return (start, o.carried)
    }

    public var fadeBegun: (startPlayerFrame: Int64, from: Float)? {
        guard let b = fade?.begun, let start = playerFrame(ofNodeSample: b.startSample) else { return nil }
        return (start, b.from)
    }

    public func endFade() { fade?.release() }

    public func beginHold(frames: Int, snap: Int) -> Bool {
        guard fadeInPath, let fade, frames > 0, player.isPlaying else { return false }
        fade.hold(frames: frames, snap: snap)
        return true
    }

    public func endHold(frames: Int) { fade?.resume(frames: frames) }

    public var holdEnded: (startPlayerFrame: Int64, from: Float)? {
        guard let r = fade?.resumed, let start = playerFrame(ofNodeSample: r.startSample) else { return nil }
        return (start, r.from)
    }

    /// Schedule *buffer*, its samples pinned in RAM (`RealtimeMemory`) until
    /// the player has rendered them: the render thread reads them, and a page
    /// evicted under memory pressure would stall it past its deadline.
    public func schedule(_ buffer: AVAudioPCMBuffer, atPlayerFrame frame: Int64) {
        let regions = Self.channelRegions(buffer)
        let pinned = regions.map { RealtimeMemory.pin($0.0, bytes: $0.1) }
        player.scheduleBuffer(buffer, at: AVAudioTime(sampleTime: frame, atRate: buffer.format.sampleRate),
                              options: [], completionCallbackType: .dataRendered) { _ in
            // Rendered (or dropped by a stop): released off this thread -- a
            // stop runs these inline, and the user interrupting never waits.
            RealtimeMemory.unpinLater(zip(pinned, regions).filter { $0.0 }.map { $0.1 }, keeping: buffer)
        }
    }

    static func channelRegions(_ buffer: AVAudioPCMBuffer) -> [(UnsafeRawPointer, Int)] {
        guard let data = buffer.floatChannelData else { return [] }
        let channels = buffer.format.isInterleaved ? 1 : Int(buffer.format.channelCount)
        let perChannel = Int(buffer.frameCapacity) * MemoryLayout<Float>.stride
            * (buffer.format.isInterleaved ? Int(buffer.format.channelCount) : 1)
        return (0..<channels).map { (UnsafeRawPointer(data[$0]), perChannel) }
    }

    public func play() { if engine.isRunning || engine.manualRenderingMode == .offline { player.play() } }
    public func pause() { player.pause() }
    public func stop() { player.stop() }
    public var isPlaying: Bool { player.isPlaying }

    /// The last render time, only when it is a valid time: before the
    /// player has been rendered once, `lastRenderTime` is an invalid
    /// AVAudioTime and `playerTime(forNodeTime:)` raises on it.
    private var lastPlayerTime: (node: AVAudioTime, player: AVAudioTime)? {
        guard let nt = player.lastRenderTime, nt.isSampleTimeValid || nt.isHostTimeValid,
              let pt = player.playerTime(forNodeTime: nt), pt.isSampleTimeValid else { return nil }
        return (nt, pt)
    }

    public var renderedPlayerFrame: Int64? { lastPlayerTime?.player.sampleTime }

    public var renderAnchor: (hostTime: UInt64, playerFrame: Int64)? {
        guard let (nt, pt) = lastPlayerTime else { return nil }
        return (hostTimeOverride ?? (nt.isHostTimeValid ? nt.hostTime : 0), pt.sampleTime)
    }

    public var outputLatency: Double {
        guard engine.manualRenderingMode != .offline else { return 0 }
        return engine.outputNode.presentationLatency
    }

    public var schedulingLeadFrames: Int64 {
        let rate = format?.sampleRate ?? 48_000
        let quantum = Double(engine.outputNode.auAudioUnit.maximumFramesToRender)
        let outRate = engine.outputNode.outputFormat(forBus: 0).sampleRate
        // Two render quanta at the player's rate: one being rendered, one queued.
        let seconds = outRate > 0 ? 2 * quantum / outRate : 0.02
        return Int64((seconds * rate).rounded(.up))
    }
}

// MARK: - Utterance track

/// One utterance's text, words, reference samples and placement on the
/// player timeline.
public final class UtteranceTrack: @unchecked Sendable {
    // @unchecked: mutated only on the audio-control queue.
    public struct Segment: Sendable, Equatable {
        public var utteranceFrame: Int
        public var playerFrame: Int64
        public var count: Int
    }

    public let requestId: String
    public let text: String
    public let enqueuedAt: UInt64
    public private(set) var sampleRate: Double = 0
    public private(set) var words: [WordMark] = []
    public private(set) var segments: [Segment] = []
    /// Daniel's samples, kept ONLY in memory as the echo reference while the
    /// utterance can still be heard; released by `releaseReference()`.
    public private(set) var reference: [Float] = []
    public private(set) var renderedFrames = 0
    public var renderDone = false
    /// Queued behind an utterance that was still playing: its first buffer
    /// was OWED the moment that one ended (a pause there is a gap, not the
    /// natural silence before a new reply).
    public internal(set) var queuedBehind = false
    /// Playback gaps: buffers that reached the player after the audio before
    /// them had finished, so the listener heard silence where speech was due
    /// -- how many, and how long in all (player frames).
    public private(set) var gaps = 0
    public private(set) var gapFrames: Int64 = 0
    /// The longest single gap (player frames): what a cushion must cover.
    public private(set) var maxGapFrames: Int64 = 0

    /// Of `gapFrames`, the frames the queue explains (see `PlaybackQuality`).
    public private(set) var gapQueuedFrames: Int64 = 0
    /// The longest a rendered buffer waited before it was scheduled (seconds).
    public private(set) var queueWaitMax: Double = 0

    /// A buffer reached the player `frames` late, having waited `waited`
    /// seconds after it was rendered (nil: not measured).
    func noteGap(frames: Int64, waited: Double? = nil) {
        if let w = waited { queueWaitMax = max(queueWaitMax, w) }
        guard frames > 0 else { return }
        gaps += 1
        gapFrames += frames
        maxGapFrames = max(maxGapFrames, frames)
        // Scheduled `w` sooner, the player would have been `w * rate` frames
        // less far past it: that much of the gap is the wait's.
        if let w = waited, sampleRate > 0 { gapQueuedFrames += min(frames, Int64((w * sampleRate).rounded())) }
    }

    /// The silence the queue explains, in milliseconds.
    public var gapQueuedMs: Double { sampleRate > 0 ? Double(gapQueuedFrames) / sampleRate * 1000 : 0 }

    /// The gap total in milliseconds (0 before the rate is known).
    public var gapMs: Double { sampleRate > 0 ? Double(gapFrames) / sampleRate * 1000 : 0 }

    public init(requestId: String, text: String, enqueuedAt: UInt64 = HostClock.now) {
        self.requestId = requestId
        self.text = text
        self.enqueuedAt = enqueuedAt
    }

    func setRate(_ r: Double) { if sampleRate == 0 { sampleRate = r } }

    func add(word: WordMark) {
        let i = words.firstIndex(where: { $0.frame > word.frame }) ?? words.count
        words.insert(word, at: i)
    }

    func append(_ buffer: AVAudioPCMBuffer, atPlayerFrame frame: Int64) {
        let n = Int(buffer.frameLength)
        segments.append(Segment(utteranceFrame: renderedFrames, playerFrame: frame, count: n))
        if let ch = buffer.floatChannelData?[0] {
            reference.append(contentsOf: UnsafeBufferPointer(start: ch, count: n))
        }
        renderedFrames += n
    }

    func releaseReference() { reference = [] }

    public var firstPlayerFrame: Int64? { segments.first?.playerFrame }
    public var lastPlayerFrame: Int64? { segments.last.map { $0.playerFrame + Int64($0.count) } }

    /// The utterance frame at a player frame (nil before the start; clamps at the end).
    public func utteranceFrame(atPlayerFrame p: Int64) -> Int? {
        guard let first = segments.first, p >= first.playerFrame else { return nil }
        var best = 0
        for s in segments {
            if p < s.playerFrame { return best }               // in a starvation gap: the last frame played
            if p < s.playerFrame + Int64(s.count) { return s.utteranceFrame + Int(p - s.playerFrame) }
            best = s.utteranceFrame + s.count
        }
        return best
    }

    /// Reference sample at a player frame (0 in gaps / outside).
    public func referenceSample(atPlayerFrame p: Int64) -> Float {
        for s in segments where p >= s.playerFrame && p < s.playerFrame + Int64(s.count) {
            let i = s.utteranceFrame + Int(p - s.playerFrame)
            return i < reference.count ? reference[i] : 0
        }
        return 0
    }

    /// Overlay this track's reference over player frames [a, a + out.count)
    /// onto `out` (nonzero samples only, as `referenceSample` would give them
    /// one by one); returns how many it wrote. O(span + log segments):
    /// segments are appended in player order, so the first overlap is found
    /// by bisection and the rest are walked once.
    @discardableResult
    func overlayReference(fromPlayerFrame a: Int64, into out: inout [Float]) -> Int {
        let end = a + Int64(out.count)
        var lo = 0, hi = segments.count
        while lo < hi {                                   // first segment ending after a
            let mid = (lo + hi) / 2
            if segments[mid].playerFrame + Int64(segments[mid].count) <= a { lo = mid + 1 } else { hi = mid }
        }
        var written = 0
        var k = lo
        while k < segments.count, segments[k].playerFrame < end {
            let sg = segments[k]
            let from = max(a, sg.playerFrame), to = min(end, sg.playerFrame + Int64(sg.count))
            if from < to {
                for p in from..<to {
                    let i = sg.utteranceFrame + Int(p - sg.playerFrame)
                    guard i < reference.count else { break }
                    let v = reference[i]
                    if v != 0 { out[Int(p - a)] = v; written += 1 }
                }
            }
            k += 1
        }
        return written
    }

    /// The voice's level was `gains[k]` at player frame `start + k`: the
    /// reference there becomes what was really played. Frames in a starvation
    /// gap have no sample to change.
    func scaleReference(fromPlayerFrame start: Int64, by gains: [Float]) {
        let end = start + Int64(gains.count)
        for sg in segments where sg.playerFrame + Int64(sg.count) > start && sg.playerFrame < end {
            for p in max(start, sg.playerFrame)..<min(end, sg.playerFrame + Int64(sg.count)) {
                let i = sg.utteranceFrame + Int(p - sg.playerFrame)
                guard i < reference.count else { break }
                reference[i] = reference[i].isFinite ? reference[i] * gains[Int(p - start)] : 0
            }
        }
    }

    /// The voice was faded out from player frame `start`: the reference from
    /// there on becomes what was really played -- `faded` (the samples of
    /// player frames `start...`), then silence from `silentFrom`. Frames in
    /// a starvation gap have no sample to change.
    func fadeReference(fromPlayerFrame start: Int64, to faded: [Float], silentFrom: Int64) {
        for sg in segments where sg.playerFrame + Int64(sg.count) > start {
            for p in max(start, sg.playerFrame)..<(sg.playerFrame + Int64(sg.count)) {
                let i = sg.utteranceFrame + Int(p - sg.playerFrame)
                guard i < reference.count else { break }
                let k = Int(p - start)
                reference[i] = p < silentFrom && k < faded.count ? faded[k] : 0
            }
        }
    }

    /// What had been HEARD when the utterance frame `heard` left the speaker.
    public func heard(atUtteranceFrame heard: Int) -> HeardReport {
        let started = words.lastIndex(where: { $0.frame <= heard })
        var complete: Int? = nil
        if let s = started {
            // A word is complete when the next word (or the end) began before `heard`.
            let end = s + 1 < words.count ? words[s + 1].frame : (renderDone ? renderedFrames : Int.max)
            complete = heard >= end ? s : (s > 0 ? s - 1 : nil)
        }
        let utf16End: Int = started.map { words[$0].location + words[$0].length } ?? 0
        let ns = text as NSString
        let endClamped = min(utf16End, ns.length)
        let heardText = ns.substring(to: endClamped)
        return HeardReport(requestId: requestId, wordIndex: started, completeWordIndex: complete,
                           heardCharEnd: heardText.unicodeScalars.count, heardText: heardText,
                           totalChars: text.unicodeScalars.count, heardFrames: heard, renderedFrames: renderedFrames)
    }
}

/// The word-precise answer to "what did the user hear".
public struct HeardReport: Sendable, Equatable, Codable {
    public var requestId: String
    /// Index (0-based) of the word in progress, nil when none had started.
    public var wordIndex: Int?
    /// Index of the last word heard whole.
    public var completeWordIndex: Int?
    /// End of the heard text in Unicode scalars (Python `str` indices).
    public var heardCharEnd: Int
    public var heardText: String
    public var totalChars: Int
    public var heardFrames: Int
    public var renderedFrames: Int

    enum CodingKeys: String, CodingKey {
        case requestId = "request_id", wordIndex = "word_index", completeWordIndex = "complete_word_index"
        case heardCharEnd = "heard_char_end", heardText = "heard_text", totalChars = "total_chars"
        case heardFrames = "heard_frames", renderedFrames = "rendered_frames"
    }
}

// MARK: - Mouth

/// How an utterance played: the gaps the listener heard (see `UtteranceTrack.gaps`).
public struct PlaybackQuality: Sendable, Codable, Equatable {
    public var gaps: Int
    public var gapMs: Double
    public var playedMs: Double
    /// Of `gapMs`, the silence the queue explains: had each late buffer been
    /// scheduled when it was rendered, that much of its gap would not have
    /// happened. The rest (`gapRenderMs`) the synthesizer was late for.
    public var gapQueuedMs: Double
    public var gapRenderMs: Double
    /// The longest a rendered buffer waited before it was scheduled.
    public var queueWaitMaxMs: Double
    public init(gaps: Int, gapMs: Double, playedMs: Double, gapQueuedMs: Double = 0, queueWaitMaxMs: Double = 0) {
        self.gaps = gaps; self.gapMs = gapMs; self.playedMs = playedMs
        self.gapQueuedMs = min(gapQueuedMs, gapMs)
        self.gapRenderMs = max(0, gapMs - self.gapQueuedMs)
        self.queueWaitMaxMs = queueWaitMaxMs
    }
    enum CodingKeys: String, CodingKey {
        case gaps, gapMs = "gap_ms", playedMs = "played_ms", gapQueuedMs = "gap_queued_ms",
             gapRenderMs = "gap_render_ms", queueWaitMaxMs = "queue_wait_max_ms"
    }
}

public enum MouthEvent: Sendable {
    case started(requestId: String)
    case finished(requestId: String, playback: PlaybackQuality)
    case dropped(requestId: String, reason: String)
    case stopped(StopReport)
}

/// What had silenced the voice when a stop came (a stop's own fade, or the
/// soft pause before it -- 2026-11-17: talking over JARVIS made no click
/// because the pause at the onset had already faded Daniel out over 15 ms
/// before the stop arrived, and the stop reported "cut").
public enum StopSilencing: String, Sendable, Codable, Equatable {
    /// The stop faded the playing voice out (`stopFadeMs`).
    case stopFade = "stop_fade"
    /// A pause was still fading him out; the stop took the fade over where
    /// it was (`pauseFadeMs`, then `stopFadeMs`).
    case pauseFadeThenStopFade = "pause_fade_then_stop_fade"
    /// The pause before it had faded him to silence (`pauseFadeMs`): the stop
    /// had nothing audible left to fade.
    case pauseFade = "pause_fade"
    /// The pause before it had cut him (no fade on this surface, or set to 0).
    case pauseCut = "pause_cut"
    /// He was playing and the stop cut him (no fade on this surface, or set to 0).
    case cut
    /// Nothing was playing.
    case nothingPlaying = "nothing_playing"
}

public struct StopReport: Sendable, Codable, Equatable {
    public var heard: HeardReport?
    public var reason: String
    /// Request entering the control queue → player stopped.
    public var stopLatencyMs: Double
    /// Acoustic tail after the stop (device + presentation latency).
    public var outputLatencyMs: Double
    public var droppedQueued: [String]
    /// How long the voice takes to reach silence from the stop (0: it was cut
    /// -- nothing was playing, it was paused, or this surface cannot fade).
    public var stopFadeMs: Double = 0
    /// What had silenced the voice: this stop's fade, or the pause before it.
    public var silencedBy: StopSilencing = .cut
    /// The fade of the pause before the stop, when one ran (0: none).
    public var pauseFadeMs: Double = 0

    enum CodingKeys: String, CodingKey {
        case heard, reason
        case stopLatencyMs = "stop_latency_ms", outputLatencyMs = "output_latency_ms"
        case droppedQueued = "dropped_queued", stopFadeMs = "stop_fade_ms"
        case silencedBy = "silenced_by", pauseFadeMs = "pause_fade_ms"
    }
}

/// Owns the player and the speech queue. Every mutation on `queue`.
public final class Mouth: @unchecked Sendable {
    // @unchecked: all state is confined to `queue` (the audio-control queue).

    public let queue: DispatchQueue
    private let surface: PlaybackSurface
    private var tracks: [UtteranceTrack] = []      // [0] is current
    private var nextPlayerFrame: Int64 = 0
    private var paused = false
    private var events: AsyncStream<MouthEvent>.Continuation?
    public let eventStream: AsyncStream<MouthEvent>
    /// How long after its last frame an utterance's reference is kept (echo tail).
    private let referenceTailSeconds: Double
    private var retired: [UtteranceTrack] = []
    /// `player.stop()` restarts the player's own timeline at 0. Tracks keep
    /// GLOBAL frames (base + local), so a reference rendered before a stop can
    /// still be found after it — which is exactly when a barge-in's raw segment
    /// is measured.
    private var timelineBase: Int64 = 0
    /// (host time, global frame) observed by `poll()`: maps the past, across stops.
    /// `playing == false` marks a pause or stop: host times from there until
    /// the next playing anchor were SILENT, whatever the timeline extrapolates.
    private var anchors: [(host: UInt64, frame: Int64, playing: Bool)] = []
    /// The host time of the last render at which Daniel was audible (nil:
    /// never): answers "was he heard since t?" in O(1) (`audible(since:)`),
    /// for a reader that needs no samples of him.
    private var lastAudibleHost: UInt64?
    /// What had been heard when the player paused (a paused player reports no
    /// render time, so the position is taken as it pauses).
    private var pausedHeard: Int64?
    private let anchorLimit: Int

    /// The playback cushion, learned: the longest gap (seconds) of each of
    /// the last `cushionUtterances` utterances. Speech that starts with
    /// nothing owed -- a reply's first audio, or the audio after a gap -- is
    /// scheduled the largest of them ahead (at most `cushionMaxSeconds`), so a
    /// render as late as the recent ones still lands before it is due; a
    /// clean run lets the cushion go.
    private var recentGaps: [Double] = []
    private let cushionUtterances: Int
    private let cushionMaxSeconds: Double

    /// How long a stopped voice takes to reach silence, and how much of that
    /// end may be given up to land on a zero crossing (0: a stop is a cut).
    private let stopFadeSeconds: Double
    private let stopFadeSnapSeconds: Double

    /// How long a paused voice takes to reach silence (and how much of that
    /// may be given up to land on a zero crossing), and how long it takes to
    /// come back (0: the player is paused and played, as a cut).
    private let pauseFadeSeconds: Double
    private let pauseFadeSnapSeconds: Double
    private let resumeFadeSeconds: Double

    /// A pause held by the surface's fade stage (see the file's notes on PAUSE).
    private struct Hold {
        var frames: Int
        var snap: Int
        var rate: Double
        /// Its fade to silence is known to the reference (`ramps`).
        var begun = false
        /// The global player frame from which he is silent -- the frame he
        /// goes on with. nil while he is still fading.
        var silentFrom: Int64?
    }
    private var hold: Hold?
    /// A resume whose fade in has not been rendered yet: its length.
    private var resuming: Int?

    /// A change of the voice's level over player frames, for Daniel's
    /// reference: `total` frames from `from` to `to`, beginning at global
    /// frame `start`, cut short at `end` when something else took over.
    private struct Ramp {
        var start: Int64
        var total: Int
        var from: Float
        var to: Float
        var end: Int64?
        /// The reference holds it up to here.
        var applied: Int64
        var limit: Int64 { min(start + Int64(total), end ?? Int64.max) }
    }
    private var ramps: [Ramp] = []
    /// A ramp was asked for and has not been rendered yet: it begins at the
    /// first frame the surface renders after this global frame, so no ramp
    /// before it is applied past here until its start is known.
    private var rampCap: Int64?
    /// The stop's fade has been rendered and the ramps before it ended there.
    private var stopRampKnown = true

    /// Hold back the ramps already known until a newly asked one has begun.
    private func capRamps() {
        rampCap = timelineBase + (surface.renderedPlayerFrame ?? 0)
    }

    /// A stop whose voice is still fading out: decided and reported, the
    /// player not yet stopped (see the file's notes on STOP).
    private struct Stopping {
        var begunAt: UInt64
        /// Seconds after the stop by which the player is stopped whatever the
        /// fade says (an engine that is not rendering never finishes one).
        /// Measured on ONE clock at a time: the wall clock only while the
        /// engine has rendered nothing since the stop (the wall is then the
        /// only clock that moves), else the engine's own render time from its
        /// anchor at the stop. Mixed, a test thread paused mid-fade passed the
        /// wall deadline while the offline engine was still rendering the fade,
        /// and the stop was cut short (StopFadeTests under load, 2026-11-26).
        var deadline: Double
        /// The newest anchor when the stop began (nil: none yet).
        var engineAt: UInt64?
        var frames: Int
        var snap: Int
        var rate: Double
        var heardFrame: Int64?
        var lastGlobal: Int64
    }
    private var stopping: Stopping?
    /// What was asked of the surface while a stop was fading, in order: done
    /// when the player has stopped.
    private var afterStop: [() -> Void] = []

    public init(surface: PlaybackSurface, queue: DispatchQueue, referenceTailSeconds: Double, anchorLimit: Int = 4096,
                cushionUtterances: Int = 1, cushionMaxSeconds: Double = 0,
                stopFadeSeconds: Double = 0, stopFadeSnapSeconds: Double = 0,
                pauseFadeSeconds: Double = 0, pauseFadeSnapSeconds: Double = 0, resumeFadeSeconds: Double = 0) {
        self.surface = surface
        self.queue = queue
        self.referenceTailSeconds = referenceTailSeconds
        self.anchorLimit = max(16, anchorLimit)
        self.cushionUtterances = max(1, cushionUtterances)
        self.cushionMaxSeconds = max(0, cushionMaxSeconds)
        self.stopFadeSeconds = stopFadeSeconds.isFinite ? max(0, stopFadeSeconds) : 0
        self.stopFadeSnapSeconds = stopFadeSnapSeconds.isFinite ? max(0, stopFadeSnapSeconds) : 0
        self.pauseFadeSeconds = pauseFadeSeconds.isFinite ? max(0, pauseFadeSeconds) : 0
        self.pauseFadeSnapSeconds = pauseFadeSnapSeconds.isFinite ? max(0, pauseFadeSnapSeconds) : 0
        self.resumeFadeSeconds = resumeFadeSeconds.isFinite ? max(0, resumeFadeSeconds) : 0
        var c: AsyncStream<MouthEvent>.Continuation!
        eventStream = AsyncStream { c = $0 }
        events = c
    }

    // MARK: speech queue (call on `queue`)

    /// Begin a new utterance at the back of the queue. Returns its track.
    public func enqueue(requestId: String, text: String) -> UtteranceTrack {
        dispatchPrecondition(condition: .onQueue(queue))
        let t = UtteranceTrack(requestId: requestId, text: text)
        t.queuedBehind = !tracks.isEmpty
        tracks.append(t)
        return t
    }

    /// Drop queued (not yet audible) utterances older than `maxAge` seconds.
    public func dropStale(maxAge: Double) {
        dispatchPrecondition(condition: .onQueue(queue))
        let now = HostClock.now
        tracks.removeAll { t in
            guard t.segments.isEmpty, HostClock.seconds(from: t.enqueuedAt, to: now) > maxAge else { return false }
            events?.yield(.dropped(requestId: t.requestId, reason: "stale"))
            return true
        }
    }

    public func add(format: AVAudioFormat, to t: UtteranceTrack) throws {
        dispatchPrecondition(condition: .onQueue(queue))
        t.setRate(format.sampleRate)
        if stopping != nil {
            // The player is still fading the voice before it: connecting it
            // for this format waits until it has stopped.
            afterStop.append { [weak self] in
                guard let self, self.tracks.contains(where: { $0 === t }) else { return }
                do { try self.surface.prepare(format: format) } catch {
                    self.tracks.removeAll { $0 === t }
                    self.events?.yield(.dropped(requestId: t.requestId, reason: "format"))
                }
            }
            return
        }
        try surface.prepare(format: format)
    }

    public func add(word: WordMark, to t: UtteranceTrack) {
        dispatchPrecondition(condition: .onQueue(queue))
        t.add(word: word)
    }

    /// Schedule a rendered buffer. Buffers of a later utterance wait behind the
    /// current one's (scheduled back-to-back on the timeline).
    /// `renderedAt`: the host time the synthesizer handed the buffer over,
    /// so how long it waited to be scheduled is measured (nil: a buffer
    /// rendered ahead on purpose, whose wait means nothing).
    public func add(buffer: AVAudioPCMBuffer, to t: UtteranceTrack, renderedAt: UInt64? = nil) {
        dispatchPrecondition(condition: .onQueue(queue))
        guard tracks.contains(where: { $0 === t }) else { return }   // stopped meanwhile
        if stopping != nil {
            // Scheduled when the player has stopped: its timeline restarts then.
            // Held back on purpose, so its wait says nothing of the queue.
            afterStop.append { [weak self] in self?.add(buffer: buffer, to: t) }
            return
        }
        let waited = renderedAt.map { max(0, HostClock.seconds(from: $0, to: HostClock.now)) }
        let now = surface.renderedPlayerFrame ?? 0
        let earliest = now + surface.schedulingLeadFrames
        let first = t.segments.isEmpty
        let owed = surface.isPlaying && (!first || t.queuedBehind)
        // Audio was owed (mid-utterance, or queued behind one that played
        // out) and arrived after the player had run past it: a gap.
        t.noteGap(frames: owed ? earliest - nextPlayerFrame : 0, waited: waited)
        // Nothing is playing ahead of it (a reply's start, or after a gap):
        // start it the learned cushion ahead, so the next render has room.
        let cushion = earliest > nextPlayerFrame ? cushionFrames(rate: buffer.format.sampleRate) : 0
        let at = max(nextPlayerFrame, earliest + cushion)
        t.append(buffer, atPlayerFrame: timelineBase + at)
        surface.schedule(buffer, atPlayerFrame: at)
        nextPlayerFrame = at + Int64(buffer.frameLength)
        if !paused && !surface.isPlaying { surface.play() }
        if first { events?.yield(.started(requestId: t.requestId)) }
    }

    public func finishRender(_ t: UtteranceTrack) {
        dispatchPrecondition(condition: .onQueue(queue))
        t.renderDone = true
        // Audio held back behind a stop's fade is added when the player has
        // stopped: whether the line has any is asked after that.
        if stopping != nil {
            afterStop.append { [weak self] in self?.dropIfSilent(t) }
        } else {
            dropIfSilent(t)
        }
    }

    /// A line whose render ended without audio has no last frame to be heard:
    /// left at the front, it held back every later line's end.
    private func dropIfSilent(_ t: UtteranceTrack) {
        if t.segments.isEmpty { drop(t, reason: "no_audio") }
    }

    /// Give up a line that will not be rendered, and say so (once: one already
    /// stopped, dropped or heard is not reported again).
    public func drop(_ t: UtteranceTrack, reason: String) {
        dispatchPrecondition(condition: .onQueue(queue))
        guard tracks.contains(where: { $0 === t }) else { return }
        tracks.removeAll { $0 === t }
        events?.yield(.dropped(requestId: t.requestId, reason: reason))
    }

    /// The cushion now, in frames at *rate*.
    func cushionFrames(rate: Double) -> Int64 {
        Int64((min(cushionMaxSeconds, recentGaps.max() ?? 0) * rate).rounded(.up))
    }

    /// The cushion now, in seconds (for status).
    public var cushionSeconds: Double { min(cushionMaxSeconds, recentGaps.max() ?? 0) }

    private func learnCushion(from t: UtteranceTrack) {
        guard t.sampleRate > 0 else { return }
        recentGaps.append(Double(t.maxGapFrames) / t.sampleRate)
        if recentGaps.count > cushionUtterances { recentGaps.removeFirst(recentGaps.count - cushionUtterances) }
    }

    /// Advance bookkeeping: retire utterances fully heard. Call periodically.
    public func poll() {
        dispatchPrecondition(condition: .onQueue(queue))
        // Only a render LATER than the last anchor is one, and none while a
        // pause holds the playhead: the player is not rendered then, and its
        // last render must not be read as speech after the silence that
        // followed it.
        if surface.isPlaying, hold?.silentFrom == nil, let a = surface.renderAnchor, a.hostTime != 0,
           anchors.last.map({ $0.host < a.hostTime }) ?? true {
            appendAnchor((a.hostTime, timelineBase + a.playerFrame, true))
            if isAudible { lastAudibleHost = a.hostTime }
        }
        settleRamps()
        if let s = stopping {
            // Stop the player once the fade has reached silence and that
            // silence has left the speaker -- or at the deadline, when the
            // engine is not rendering it.
            if let o = surface.fadeOutcome, let h = heardPlayerFrame,
               h >= timelineBase + o.startPlayerFrame + Int64(o.frames) {
                finishStop()
            } else if stopDeadlinePassed(s) {
                finishStop()
            }
        }
        guard let heardFrame = heardPlayerFrame else { return }
        while let t = tracks.first, t.renderDone, let last = t.lastPlayerFrame, heardFrame >= last {
            tracks.removeFirst()
            retired.append(t)
            let played = t.sampleRate > 0 ? Double(t.renderedFrames) / t.sampleRate * 1000 : 0
            learnCushion(from: t)
            events?.yield(.finished(requestId: t.requestId,
                                    playback: PlaybackQuality(gaps: t.gaps, gapMs: t.gapMs, playedMs: played,
                                                                    gapQueuedMs: t.gapQueuedMs, queueWaitMaxMs: t.queueWaitMax * 1000)))
        }
        if tracks.isEmpty && !retired.isEmpty {
            let tail = Int64(referenceTailSeconds * (retired.last?.sampleRate ?? 48_000))
            retired.removeAll { t in
                guard let last = t.lastPlayerFrame, heardFrame - last > tail else { return false }
                t.releaseReference(); return true
            }
        }
        if retired.count > 8 { retired.removeFirst(retired.count - 8) }
    }

    /// Has the stop's deadline passed (see `Stopping.deadline`)?
    private func stopDeadlinePassed(_ s: Stopping) -> Bool {
        // While the stop runs only renders are anchored (its own silence
        // comes with `finishStop`): an anchor newer than the one at the stop
        // is the engine's own time.
        if let latest = anchors.last?.host, latest > (s.engineAt ?? 0) {
            // The engine has rendered since the stop: its own time decides.
            let from = s.engineAt ?? latest
            return HostClock.seconds(from: from, to: latest) > s.deadline
        }
        return HostClock.seconds(from: s.begunAt, to: HostClock.now) > s.deadline
    }

    /// The host time from which a pause or stop is silent: now, or — when the
    /// engine's own clock runs ahead of the wall clock, as an offline render
    /// does — just after the last quantum it rendered.
    private var silenceFrom: UInt64 {
        max(HostClock.now, (anchors.last?.host ?? 0) &+ 1)
    }

    private func appendAnchor(_ a: (host: UInt64, frame: Int64, playing: Bool)) {
        anchors.append(a)
        if anchors.count > anchorLimit { anchors.removeFirst(anchors.count - anchorLimit) }
    }

    /// Global player frame that has left the speaker.
    public var heardPlayerFrame: Int64? {
        guard let r = surface.renderedPlayerFrame else { return nil }
        // While a stop fades, the player still plays the voice it stopped (an
        // utterance enqueued since is not on it yet).
        let rate = stopping?.rate ?? tracks.first?.sampleRate ?? retired.last?.sampleRate ?? 0
        let heard = timelineBase + r - Int64(surface.outputLatency * rate)
        // Held: what the player rendered past the silence was kept, not played.
        if let silentFrom = hold?.silentFrom { return min(heard, silentFrom) }
        return heard
    }

    /// The global player frame that was LEAVING THE SPEAKER at `hostTime`,
    /// from the anchor history (nil when none brackets it).
    public func heardPlayerFrame(atHostTime hostTime: UInt64) -> Int64? {
        dispatchPrecondition(condition: .onQueue(queue))
        let rate = playbackRate
        guard rate > 0, let a = anchors.last(where: { $0.host <= hostTime }) ?? anchors.first, a.playing else { return nil }
        let dt = HostClock.seconds(from: a.host, to: hostTime) - surface.outputLatency
        return a.frame + Int64((dt * rate).rounded())
    }

    /// Why Daniel's reference over a span starting at `hostStart` is what it
    /// is: the mouth's state when an onset is decided. Read on this queue,
    /// O(anchors). 2026-11-30 09:08:04: an onset was decided "no reference"
    /// (fill 0) while "You're welcome, the operator —" was audibly being said, and
    /// nothing said why the reference was empty.
    public func referenceTrace(hostStart: UInt64) -> ReferenceTrace {
        dispatchPrecondition(condition: .onQueue(queue))
        let rate = playbackRate
        let ms: (Int64) -> Double? = { rate > 0 ? Double($0) / rate * 1000 : nil }
        let t = tracks.first
        let heard = heardPlayerFrame
        let a = anchors.last(where: { $0.host <= hostStart }) ?? anchors.first
        let now = HostClock.now
        return ReferenceTrace(
            audibleNow: isAudible, playing: surface.isPlaying, paused: paused, playbackRate: rate,
            tracks: tracks.count, retired: retired.count, renderDone: t?.renderDone,
            playedMs: zip2(heard, t?.firstPlayerFrame).flatMap { ms(max(0, $0 - $1)) },
            leftMs: zip2(t?.lastPlayerFrame, heard).flatMap { ms(max(0, $0 - $1)) },
            sinceAudibleMs: lastAudibleHost.map { max(0, HostClock.seconds(from: $0, to: now)) * 1000 },
            anchors: anchors.count, anchorPlaying: a?.playing,
            anchorLeadMs: a.map { HostClock.seconds(from: $0.host, to: hostStart) * 1000 },
            outputLatencyMs: surface.outputLatency * 1000)
    }

    /// Was Daniel audible at any time since `hostTime` (or is he now)? O(1):
    /// for a reader that needs to know only that he was silent -- the room's
    /// idle floor -- and must never rebuild his reference on this queue for it.
    public func audible(since hostTime: UInt64) -> Bool {
        dispatchPrecondition(condition: .onQueue(queue))
        return isAudible || (lastAudibleHost.map { $0 >= hostTime } ?? false)
    }

    /// Is Daniel audible right now (or about to be)?
    public var isAudible: Bool {
        dispatchPrecondition(condition: .onQueue(queue))
        // Paused, he is silent (or on his way there) whichever way he was paused.
        guard !paused, surface.isPlaying, let t = tracks.first, let last = t.lastPlayerFrame,
              let h = heardPlayerFrame else {
            return false
        }
        return h < last || !t.renderDone
    }

    public var currentRequestId: String? { tracks.first?.requestId }

    /// Paused (reversibly) rather than playing or stopped.
    public var isPaused: Bool {
        dispatchPrecondition(condition: .onQueue(queue))
        return paused
    }

    /// Pause, reversibly. Returns the milliseconds the voice takes to reach
    /// silence (0: it was cut -- nothing was playing, the surface cannot
    /// hold, or the pause fade is set to 0).
    @discardableResult
    public func pause() -> Double {
        dispatchPrecondition(condition: .onQueue(queue))
        guard !paused else { return 0 }
        paused = true
        if stopping != nil {
            // The voice that was playing is already ending; what comes next
            // simply does not start until resumed.
            pausedHeard = nil
            return 0
        }
        settleRamps()                                   // a fade in still running is taken over where it is
        let rate = playbackRate
        let frames = Int((pauseFadeSeconds * rate).rounded())
        let snap = min(frames, Int((pauseFadeSnapSeconds * rate).rounded()))
        if frames > 0, surface.isPlaying, surface.beginHold(frames: frames, snap: snap) {
            capRamps()
            hold = Hold(frames: frames, snap: snap, rate: rate)
            resuming = nil
            pausedHeard = nil                           // known when he is silent (`settleRamps`)
            return pauseFadeSeconds * 1000
        }
        pausedHeard = heardPlayerFrame
        surface.pause()
        appendAnchor((silenceFrom, pausedHeard ?? timelineBase, false))
        return 0
    }

    /// Go on after a pause. Returns the milliseconds the voice takes to come
    /// back (0: the player was simply played).
    @discardableResult
    public func resume() -> Double {
        dispatchPrecondition(condition: .onQueue(queue))
        paused = false
        pausedHeard = nil
        if stopping != nil { return 0 }                // what waits is played when the stop is done
        if let h = hold {
            settleRamps()                               // what the pause did to the reference, first
            hold = nil
            let frames = Int((resumeFadeSeconds * h.rate).rounded())
            resuming = frames
            capRamps()
            surface.endHold(frames: frames)
            return resumeFadeSeconds * 1000
        }
        if !tracks.isEmpty { surface.play() }
        return 0
    }

    /// Why a pause here is a cut ("" when a playing voice fades and is held).
    public var pauseFadeUnavailable: String {
        dispatchPrecondition(condition: .onQueue(queue))
        return pauseFadeSeconds > 0 ? surface.fadeUnavailable : "the pause fade is set to 0"
    }

    /// Bring Daniel's reference up to what the fade stage has played: learn
    /// where a pause's fade and a resume's began, where the pause reached
    /// silence (from then he is silent in the anchor history, and "heard" is
    /// that frame), and scale the reference over every frame of a ramp that
    /// has been rendered. Call on `queue`; cheap when nothing is ramping.
    private func settleRamps() {
        if var h = hold {
            if !h.begun, let b = surface.fadeBegun {
                h.begun = true
                rampCap = nil
                beginRamp(at: timelineBase + b.startPlayerFrame, total: h.frames, from: b.from, to: 0)
            }
            if h.begun, h.silentFrom == nil, let o = surface.fadeOutcome {
                let silentFrom = timelineBase + o.startPlayerFrame + Int64(o.frames)
                h.silentFrom = silentFrom
                pausedHeard = silentFrom
                if let i = ramps.indices.last, ramps[i].to == 0, ramps[i].end == nil { ramps[i].end = silentFrom }
                // Silent from the host time that frame would have left the
                // speaker (the inverse of `heardPlayerFrame(atHostTime:)`).
                var from = silenceFrom
                if let a = anchors.last, a.playing, h.rate > 0 {
                    let leaves = HostClock.add(seconds: Double(silentFrom - a.frame) / h.rate + surface.outputLatency,
                                               to: a.host)
                    from = max(leaves, a.host &+ 1)
                }
                appendAnchor((from, silentFrom, false))
            }
            hold = h
        }
        if let frames = resuming, let r = surface.holdEnded {
            resuming = nil
            rampCap = nil
            beginRamp(at: timelineBase + r.startPlayerFrame, total: frames, from: r.from, to: 1)
        }
        if stopping != nil, !stopRampKnown, let b = surface.fadeBegun {
            // The stop's fade is applied to the reference when the player has
            // stopped (`finishStop`); what came before it ends where it began.
            stopRampKnown = true
            rampCap = nil
            endRamps(at: timelineBase + b.startPlayerFrame)
        }
        guard !ramps.isEmpty, let rendered = surface.renderedPlayerFrame else { return }
        var upTo = timelineBase + rendered
        if let cap = rampCap { upTo = min(upTo, cap) }
        for i in ramps.indices {
            let to = min(ramps[i].limit, upTo)
            guard to > ramps[i].applied else { continue }
            let r = ramps[i]
            let gains = (r.applied..<to).map { jarvis_fade_gain(Int64(r.total), r.from, r.to, $0 - r.start) }
            for t in retired + tracks { t.scaleReference(fromPlayerFrame: r.applied, by: gains) }
            ramps[i].applied = to
        }
        ramps.removeAll { $0.applied >= $0.limit }
    }

    /// A ramp begins at global frame `start`: the one before it ends there.
    private func beginRamp(at start: Int64, total: Int, from: Float, to: Float) {
        endRamps(at: start)
        ramps.append(Ramp(start: start, total: total, from: from, to: to, end: nil, applied: start))
    }

    /// Something else took the voice's level over at global frame `start`.
    private func endRamps(at start: Int64) {
        for i in ramps.indices where ramps[i].limit > start { ramps[i].end = max(start, ramps[i].start) }
    }

    /// Stop NOW. `requestedAt` is when the stop was asked for (for latency).
    /// A voice that is playing fades to silence (`fade`; see the file's notes
    /// on STOP) -- false for a stop whose engine is going away with it.
    @discardableResult
    public func stop(reason: String, requestedAt: UInt64, fade: Bool = true) -> StopReport {
        dispatchPrecondition(condition: .onQueue(queue))
        if stopping != nil { finishStop() }             // a stop during a stop: the first ends now
        settleRamps()
        let heardFrame = paused ? (pausedHeard ?? heardPlayerFrame) : heardPlayerFrame
        let current = tracks.first
        let rate = playbackRate
        let frames = Int((stopFadeSeconds * rate).rounded())
        let snap = min(frames, Int((stopFadeSnapSeconds * rate).rounded()))
        // Only a voice that is playing is faded: paused, he is already silent
        // (a paused player is not playing; a held one plays nothing), and so
        // is a player with nothing on it. A pause still fading is taken over
        // where it is: the stop's fade goes on from its level.
        let held = hold?.silentFrom != nil
        let pausing = hold                              // a pause's fade: done (held) or still running
        let wasPaused = paused
        let wasPlaying = surface.isPlaying
        let fading = fade && frames > 0 && !held && wasPlaying && surface.beginFade(frames: frames, snap: snap)
        let silencedBy: StopSilencing
        if fading {
            silencedBy = pausing != nil ? .pauseFadeThenStopFade : .stopFade
        } else if held {
            silencedBy = .pauseFade
        } else if wasPaused {
            silencedBy = .pauseCut
        } else if current == nil || !wasPlaying {
            silencedBy = .nothingPlaying
        } else {
            silencedBy = .cut
        }
        let pauseFadeMs = pausing.map { $0.rate > 0 ? Double($0.frames) / $0.rate * 1000 : 0 } ?? 0
        if !fading {                                    // ← the stop (a fade: `finishStop`)
            surface.stop()
            surface.endFade()                           // nothing is held, faded or coming back any more
            ramps.removeAll()
        }
        hold = nil
        resuming = nil
        if fading { capRamps(); stopRampKnown = false } else { rampCap = nil; stopRampKnown = true }
        let stoppedAt = HostClock.now
        pausedHeard = nil
        var heard: HeardReport? = nil
        if let t = current, let p = heardFrame {
            heard = t.heard(atUtteranceFrame: t.utteranceFrame(atPlayerFrame: p) ?? 0)
        } else if let t = current {
            heard = t.heard(atUtteranceFrame: -1)
        }
        let dropped = tracks.dropFirst().map(\.requestId)
        retired.append(contentsOf: tracks)
        let lastGlobal = tracks.compactMap(\.lastPlayerFrame).max() ?? timelineBase
        tracks.removeAll()
        paused = false
        if fading {
            let lead = rate > 0 ? Double(surface.schedulingLeadFrames) / rate : 0
            stopping = Stopping(begunAt: stoppedAt, deadline: stopFadeSeconds + surface.outputLatency + 4 * lead,
                                engineAt: anchors.last?.host,
                                frames: frames, snap: snap, rate: rate, heardFrame: heardFrame, lastGlobal: lastGlobal)
        } else {
            appendAnchor((silenceFrom, heardFrame ?? timelineBase, false))
            // Everything after the heard frame was never audible: it is no echo.
            timelineBase = max(lastGlobal, heardFrame ?? timelineBase) + 1
            nextPlayerFrame = 0                        // player.stop() resets its local timeline
        }
        let report = StopReport(heard: heard, reason: reason,
                                stopLatencyMs: HostClock.seconds(from: requestedAt, to: stoppedAt) * 1000,
                                outputLatencyMs: surface.outputLatency * 1000, droppedQueued: dropped,
                                stopFadeMs: fading ? stopFadeSeconds * 1000 : 0,
                                silencedBy: silencedBy, pauseFadeMs: pauseFadeMs)
        events?.yield(.stopped(report))
        return report
    }

    /// Whether a stop's voice is still fading out (the player not yet stopped).
    public var isStopping: Bool {
        dispatchPrecondition(condition: .onQueue(queue))
        return stopping != nil
    }

    /// Why a stop here is a cut ("" when a playing voice fades).
    public var stopFadeUnavailable: String {
        dispatchPrecondition(condition: .onQueue(queue))
        return stopFadeSeconds > 0 ? surface.fadeUnavailable : "the stop fade is set to 0"
    }

    /// The fade is over (or its deadline came): the player stops, Daniel's
    /// reference becomes what was really played, the timeline moves on, and
    /// what was asked of the surface meanwhile is done.
    private func finishStop() {
        guard let s = stopping else { return }
        stopping = nil
        var silentFrom: Int64? = nil
        if let o = surface.fadeOutcome {                // read while the player still plays
            let start = timelineBase + o.startPlayerFrame
            silentFrom = start + Int64(o.frames)
            // A ramp it took over (a pause, a resume) ends where it began.
            endRamps(at: start)
            settleRamps()
            // The same arithmetic over the same samples the unit was given
            // gives the samples it played; where it reached silence, and the
            // level it began from, are its own word.
            let from = surface.fadeBegun?.from ?? 1
            var faded = reference(fromPlayerFrame: start, count: o.frames).samples
            for k in faded.indices {
                faded[k] = faded[k].isFinite ? faded[k] * jarvis_fade_gain(Int64(s.frames), from, 0, Int64(k)) : 0
            }
            for t in retired { t.fadeReference(fromPlayerFrame: start, to: faded, silentFrom: silentFrom!) }
        }
        ramps.removeAll()
        rampCap = nil
        stopRampKnown = true
        if let a = surface.renderAnchor, a.hostTime != 0, anchors.last.map({ $0.host < a.hostTime }) ?? true {
            appendAnchor((a.hostTime, timelineBase + a.playerFrame, true))
        }
        surface.stop()
        surface.endFade()
        let end = silentFrom ?? s.heardFrame ?? timelineBase
        appendAnchor((silenceFrom, end, false))
        timelineBase = max(s.lastGlobal, end) + 1
        nextPlayerFrame = 0                            // player.stop() resets its local timeline
        let waiting = afterStop
        afterStop = []
        for work in waiting { work() }
    }

    /// Daniel's reference over a player-frame range (zeros where silent),
    /// from the current and recently finished utterances.
    public func reference(fromPlayerFrame a: Int64, count: Int) -> (samples: [Float], rate: Double, activeFrames: Int) {
        dispatchPrecondition(condition: .onQueue(queue))
        var out = [Float](repeating: 0, count: max(0, count))
        var active = 0
        let all = retired + tracks
        for t in all {
            guard let first = t.firstPlayerFrame, let last = t.lastPlayerFrame,
                  last > a, first < a + Int64(count), !t.reference.isEmpty else { continue }
            active += t.overlayReference(fromPlayerFrame: a, into: &out)
        }
        let rate = (tracks.first ?? retired.last)?.sampleRate ?? 0
        return (out, rate, active)
    }

    /// Daniel's reference as it LEFT THE SPEAKER over a host-time span, at the
    /// player's rate. Mapped in short chunks through the anchor history, so a
    /// span crossing a pause, a stop or a restart is silent where Daniel was.
    public func reference(hostStart: UInt64, seconds: Double, chunkSeconds: Double) -> (samples: [Float], rate: Double, activeFrames: Int) {
        dispatchPrecondition(condition: .onQueue(queue))
        let pr = playbackRate
        guard pr > 0, seconds > 0 else { return ([], 0, 0) }
        let chunk = max(1, Int((chunkSeconds * pr).rounded()))
        let total = Int((seconds * pr).rounded())
        var out = [Float](); out.reserveCapacity(total)
        var active = 0
        var done = 0
        while done < total {
            let n = min(chunk, total - done)
            let host = HostClock.add(seconds: Double(done) / pr, to: hostStart)
            if let f = heardPlayerFrame(atHostTime: host) {
                let r = reference(fromPlayerFrame: f, count: n)
                out += r.samples
                active += r.activeFrames
            } else {
                out += [Float](repeating: 0, count: n)
            }
            done += n
        }
        return (out, pr, active)
    }

    /// The surface's (host time, global player frame) anchor.
    public var renderAnchor: (hostTime: UInt64, playerFrame: Int64)? {
        surface.renderAnchor.map { ($0.hostTime, timelineBase + $0.playerFrame) }
    }
    public var outputLatency: Double { surface.outputLatency }
    public var playbackRate: Double { (tracks.first ?? retired.last)?.sampleRate ?? 0 }
}

/// Both, or neither.
private func zip2<A, B>(_ a: A?, _ b: B?) -> (A, B)? {
    guard let a, let b else { return nil }
    return (a, b)
}

/// The mouth's state behind one span of Daniel's reference (`Mouth.referenceTrace`):
/// what an onset decision reports, so a window with no reference while Daniel
/// was heard can be told apart from one where he was silent.
public struct ReferenceTrace: Sendable, Equatable, Codable {
    /// Is Daniel audible (or about to be: a track still rendering) now?
    public var audibleNow: Bool
    public var playing: Bool
    public var paused: Bool
    /// The player's rate (0: no track to read one from -- the reference is empty).
    public var playbackRate: Double
    /// Tracks queued (the first is playing or next) and recently retired.
    public var tracks: Int
    public var retired: Int
    /// The current track: rendered to its end? How far into it the listener
    /// is, and how much scheduled audio is still to be heard (ms).
    public var renderDone: Bool?
    public var playedMs: Double?
    public var leftMs: Double?
    /// Since Daniel was last audible (ms; nil: never).
    public var sinceAudibleMs: Double?
    /// Render anchors held, and the one the span's start maps through: was
    /// the player playing at it, and how far the span starts after it (ms).
    public var anchors: Int
    public var anchorPlaying: Bool?
    public var anchorLeadMs: Double?
    public var outputLatencyMs: Double

    enum CodingKeys: String, CodingKey {
        case audibleNow = "audible_now", playing, paused, playbackRate = "playback_rate", tracks, retired
        case renderDone = "render_done", playedMs = "played_ms", leftMs = "left_ms"
        case sinceAudibleMs = "since_audible_ms", anchors, anchorPlaying = "anchor_playing"
        case anchorLeadMs = "anchor_lead_ms", outputLatencyMs = "output_latency_ms"
    }
}
