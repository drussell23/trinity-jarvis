//  DanielVoice.swift
//  JARVISAudio
//
//  Daniel, rendered to buffers — never to the speaker directly, never to disk.
//
//  LICENCE
//  -------
//  The macOS SLA (Tahoe §2F) permits system voices only while running the Apple
//  software, for personal use, and forbids recording or redistributing them.
//  So Daniel's samples exist only in memory: rendered by `write(...)`, scheduled
//  into the player node on THIS Mac's engine, kept as the echo canceller's and
//  the contamination estimator's reference for as long as the utterance plays,
//  and released. Nothing here writes a file, and the channel never carries
//  Daniel's audio — the backend (which may run on another machine) only ever
//  sends TEXT and receives events.
//
//  WHY `write` AND NOT `speak()` OR `say`
//  --------------------------------------
//  Echo cancellation can only cancel what the voice-processing unit renders.
//  `speak()` and `say` play through their own audio path, so the AEC has no
//  reference and the microphone hears Daniel at full strength. `write` hands
//  the PCM to us and we play it through the same engine as the VP input node.
//
//  MARKERS — MEASURED ON THIS MAC (macOS 26.6.2, compact Daniel)
//  -------------------------------------------------------------
//  `write(_:toBufferCallback:toMarkerCallback:)` never invoked its marker
//  callback in a probe of four utterances. The word markers arrived instead
//  through the delegate's `speechSynthesizer(_:willSpeak:utterance:)` —
//  `AVSpeechSynthesisMarker(mark: .word, textRange:, byteSampleOffset:)` — at
//  RENDER time, with `byteSampleOffset` in BYTES of the delivered PCM (Float32
//  mono, so ÷4 for frames; verified: offset 113664 B = 28416 frames inside a
//  35676-frame utterance). Both paths are wired and de-duplicated, so whichever
//  a given OS build uses, the words are tracked. Because they fire at render
//  time, they are mapped to PLAYBACK through the player node's sample clock
//  (`WordTimeline`), never used as "now speaking" signals.
//
//  First buffer: 578–644 ms cold, 11–14 ms warm (same probe) — hence `warm()`.
//
//  How a line's end is told, which macOS 27.3.1 changed: RenderCompletion.swift.

@preconcurrency import AVFoundation
import Foundation

/// The installed variants of the configured voice, best first.
public struct VoiceCatalog: Sendable, Equatable {
    public struct Variant: Sendable, Equatable, Codable {
        public var identifier: String
        public var name: String
        public var language: String
        /// `default` (compact) | `enhanced` | `premium`
        public var quality: String
    }

    public var variants: [Variant]
    public var best: Variant? { variants.first }

    public static let installHelp =
        "Install a better Daniel: System Settings → Accessibility → Spoken Content → System Voice → Manage Voices… → English (United Kingdom) → Daniel (Enhanced) or (Premium). The daemon picks the best installed variant at its next start."

    static func rank(_ q: AVSpeechSynthesisVoiceQuality) -> Int {
        switch q {
        case .premium: return 3
        case .enhanced: return 2
        default: return 1
        }
    }

    static func label(_ q: AVSpeechSynthesisVoiceQuality) -> String {
        switch q {
        case .premium: return "premium"
        case .enhanced: return "enhanced"
        default: return "default"
        }
    }

    /// Variants whose name and language match, ranked by quality.
    public static func discover(name: String, language: String,
                                voices: [AVSpeechSynthesisVoice] = AVSpeechSynthesisVoice.speechVoices()) -> VoiceCatalog {
        let wantLang = language.replacingOccurrences(of: "_", with: "-").lowercased()
        let matches = voices.filter {
            $0.name.localizedCaseInsensitiveContains(name)
                && $0.language.replacingOccurrences(of: "_", with: "-").lowercased() == wantLang
        }
        let sorted = matches.sorted { rank($0.quality) > rank($1.quality) }
        return VoiceCatalog(variants: sorted.map {
            Variant(identifier: $0.identifier, name: $0.name, language: $0.language, quality: label($0.quality))
        })
    }
}

/// A word Daniel will say, at a frame offset into its own utterance.
public struct WordMark: Sendable, Equatable {
    public var frame: Int
    public var location: Int
    public var length: Int
}

/// One piece of a render in progress.
public enum RenderPiece: @unchecked Sendable {
    // @unchecked: the buffer is handed from the synthesizer's thread to the
    // audio-control queue exactly once and never touched by the producer again.
    case format(AVAudioFormat)
    /// A rendered buffer and the host time the synthesizer handed it over:
    /// how long it then waited before it was scheduled is measured from here.
    case buffer(AVAudioPCMBuffer, renderedAt: UInt64)
    case word(WordMark)
    case done
    case failed(String)
}

/// What the daemon needs of a voice: text in, PCM out. The daemon holds it as
/// this, so a voice that hangs can be stood in for.
@MainActor
public protocol VoiceRendering: AnyObject, Sendable {
    var catalog: VoiceCatalog { get }
    var hasVoice: Bool { get }
    /// How the latest render ended (nil before the first).
    var lastEnding: RenderEnding? { get }
    func update(policy: RenderCompletionPolicy)
    func warm() async -> VoiceWarmth
    func render(_ text: String) -> AsyncStream<RenderPiece>
    func cancel()
}

/// What warming the voice found.
public struct VoiceWarmth: Sendable, Equatable {
    public var seconds: Double
    /// Why it rendered nothing; nil when it did.
    public var failure: String?
}

/// Renders utterances with Daniel into PCM. Main-actor bound: the
/// synthesizer's delegate callbacks are delivered on the main thread.
@MainActor
public final class SpeechRenderer: NSObject, AVSpeechSynthesizerDelegate, VoiceRendering {
    /// Why a line with no audio in it failed.
    public static let silentReason = "synthesizer_silent"

    private var synthesizer = AVSpeechSynthesizer()
    private var voice: AVSpeechSynthesisVoice?
    private var policy: RenderCompletionPolicy
    public private(set) var catalog: VoiceCatalog
    public private(set) var lastEnding: RenderEnding?
    /// The lines rendering, keyed by the utterance object, each with the
    /// synthesizer it was given to.
    ///
    /// ONE LINE TO A SYNTHESIZER AT A TIME. A line written to a synthesizer
    /// that is still rendering another gets one frame of audio and no word
    /// marks (macOS 27.3.1, measured 8 of 8) -- and a line given up, or
    /// cancelled, is still being rendered: `stopSpeaking` does not end a
    /// `write`. So a line that finds the synthesizer busy takes a new one
    /// (`free`), which costs its first audio about 250 ms (261 ms against 14
    /// reused, measured) -- the reason one is kept for the lines that follow
    /// each other, which is every line but the first reply during the warm-up
    /// and the reply after a barge-in that caught a line mid-render.
    private var lines: [ObjectIdentifier: (sink: Sink, synthesizer: AVSpeechSynthesizer)] = [:]

    /// The synthesizer calls back on threads it chooses (buffers and markers
    /// may arrive on different ones), so the little state a sink keeps is
    /// guarded. Not a render thread: a lock is fine here.
    ///
    /// WHEN the line ends is `RenderCompletion`'s to say; the sink tells it
    /// what arrived, asks again when it said to, and ends the stream once.
    final class Sink: @unchecked Sendable {
        let cont: AsyncStream<RenderPiece>.Continuation
        private let lock = NSLock()
        private var bytesPerFrame = 4
        private var seen = Set<Int64>()
        private var sentFormat = false
        private var completion: RenderCompletion
        /// Ends the stream and lets the sink go (set once, by `render`;
        /// called once, by whichever signal, wait or cancel ends the line).
        var onComplete: (() -> Void)?

        init(_ c: AsyncStream<RenderPiece>.Continuation, characters: Int = 0,
             policy: RenderCompletionPolicy = .standard) {
            cont = c
            completion = RenderCompletion(characters: characters, policy: policy, startedAt: Self.now)
        }

        private static var now: Double { HostClock.seconds(ofTicks: HostClock.now) }

        /// How the line ended (nil while it renders).
        var ending: RenderEnding? { lock.withLock { completion.ending } }
        /// Whether any audio came.
        var silent: Bool { lock.withLock { completion.audioSeconds == 0 } }

        /// Hold the line to its budget from here (`render`, as it starts).
        func watch() { advance { _, _ in } }

        /// One buffer from the synthesizer's buffer callback: its format the
        /// first time, then its audio -- or, empty, the end of its audio.
        func received(_ pcm: AVAudioPCMBuffer) {
            if noteFormat(pcm.format) { cont.yield(.format(pcm.format)) }
            guard pcm.frameLength > 0 else { note(lastBuffer: true); return }
            // Handed over before it is counted: a wait that ends the line
            // between the two finds it already in the stream.
            if case .terminated = cont.yield(.buffer(pcm, renderedAt: HostClock.now)) { lateAudio(pcm) }
            noteBuffer(pcm)
        }

        /// Only moves the line's end later: the wait already running asks again.
        func noteBuffer(_ b: AVAudioPCMBuffer) {
            let seconds = Double(b.frameLength) / b.format.sampleRate
            lock.withLock { completion.audio(seconds: seconds, at: Self.now) }
        }

        /// The closing buffer (`lastBuffer: true`) or the delegate's finish arrived.
        func note(lastBuffer closing: Bool) {
            advance { line, now in closing ? line.closed(at: now) : line.finished(at: now) }
        }

        /// Abandon the line: its stream ends now.
        func cancel() {
            let done = lock.withLock { completion.cancel() ? takeOnComplete() : nil }
            done?()
        }

        /// Tell the line what happened, then end it if that ended it, else ask
        /// again when it is next due.
        private func advance(_ happened: (inout RenderCompletion, Double) -> Void) {
            lock.lock()
            let now = Self.now
            happened(&completion, now)
            let before = completion.ending, ended = completion.settle(at: now), due = completion.due.at
            let done = ended == nil ? nil : takeOnComplete()
            lock.unlock()
            if let ended { said(ended); done?(); return }
            guard before == nil else { return }
            DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + max(0, due - now)) {
                self.advance { _, _ in }
            }
        }

        /// With the lock held: the closure, given up so it can run only once.
        private func takeOnComplete() -> (() -> Void)? {
            defer { onComplete = nil }
            return onComplete
        }

        private func said(_ ending: RenderEnding) {
            switch ending {
            case .unfinished: log("the synthesizer never said it finished: the line ends without its later word marks")
            case .watchdog: log("the synthesizer did not say the line was over within its budget: it ends here")
            case .closed, .quiet, .cancelled: break
            }
        }

        private func lateAudio(_ pcm: AVAudioPCMBuffer) {
            guard ending != .cancelled else { return }         // abandoned: nobody waits for it
            log("\(pcm.frameLength) frames came after the line had ended, and were not played (tts_post_finish_quiesce_ms)")
        }

        private func log(_ line: String) {
            FileHandle.standardError.write(Data("[SpeechRenderer] \(line)\n".utf8))
        }

        /// True the first time only.
        func noteFormat(_ f: AVAudioFormat) -> Bool {
            lock.lock(); defer { lock.unlock() }
            guard !sentFormat else { return false }
            sentFormat = true
            bytesPerFrame = Int(f.streamDescription.pointee.mBytesPerFrame)
            return true
        }

        /// One word mark. Both channels deliver each (the marker callback and
        /// the delegate), so the second is dropped here.
        ///
        /// MARKS CAN BE MISSING, AND THIS CANNOT WAIT FOR THEM. The synthesizer
        /// hands them over through Swift's shared task pool, a thread to a
        /// core, and drops them when none comes free before the line has
        /// finished: the line has all its audio and no marks, and they are
        /// not delivered later (macOS 27.3.1, eight cores: 10 lines of 10
        /// with eight tasks busy, none with seven). A line without marks is
        /// one a stop cannot report the heard words of.
        func word(_ m: AVSpeechSynthesisMarker) {
            guard m.mark == .word else { return }
            let key = Int64(m.textRange.location) << 32 | Int64(m.byteSampleOffset & 0xffff_ffff)
            lock.lock()
            let fresh = seen.insert(key).inserted
            let bpf = max(1, bytesPerFrame)
            lock.unlock()
            guard fresh else { return }
            cont.yield(.word(WordMark(frame: m.byteSampleOffset / bpf,
                                      location: m.textRange.location, length: m.textRange.length)))
        }
    }

    /// Sinks reachable from the nonisolated delegate callback.
    private let delegateSinks = SinkTable()

    private final class SinkTable: @unchecked Sendable {
        private let lock = NSLock()
        private var table: [ObjectIdentifier: Sink] = [:]
        func set(_ k: ObjectIdentifier, _ s: Sink?) { lock.lock(); table[k] = s; lock.unlock() }
        func get(_ k: ObjectIdentifier) -> Sink? { lock.lock(); defer { lock.unlock() }; return table[k] }
        func removeAll() { lock.lock(); table.removeAll(); lock.unlock() }
    }

    public init(name: String, language: String, policy: RenderCompletionPolicy = .standard) {
        catalog = VoiceCatalog.discover(name: name, language: language)
        self.policy = policy
        super.init()
        synthesizer.delegate = self
        if let id = catalog.best?.identifier { voice = AVSpeechSynthesisVoice(identifier: id) }
    }

    public var hasVoice: Bool { voice != nil }

    /// The bounds of the lines rendered from now on.
    public func update(policy: RenderCompletionPolicy) { self.policy = policy }

    /// Pay the first-call cost (~0.6 s measured) before anyone is waiting.
    /// Renders a short phrase to a buffer and discards it; nothing is played.
    public func warm() async -> VoiceWarmth {
        let t0 = HostClock.now
        var failure: String?
        for await piece in render("Ready.") { if case .failed(let why) = piece { failure = why } }
        return VoiceWarmth(seconds: HostClock.seconds(from: t0, to: HostClock.now), failure: failure)
    }

    /// Render `text`. The stream yields the PCM format, buffers and word marks
    /// as the synthesizer produces them, then `.done` -- or `.failed`, when it
    /// produced no audio at all.
    public func render(_ text: String) -> AsyncStream<RenderPiece> {
        AsyncStream { cont in
            guard let voice else {
                cont.yield(.failed("voice not installed")); cont.finish(); return
            }
            let utterance = AVSpeechUtterance(string: text)
            utterance.voice = voice
            let sink = Sink(cont, characters: text.count, policy: policy)
            let key = ObjectIdentifier(utterance)
            sink.onComplete = { [weak self, unowned sink] in
                let ending = sink.ending ?? .cancelled
                let silent = ending == .watchdog && sink.silent
                // Asked for before the stream ends: whoever read it to its end
                // asks for the next line after this, not before.
                Task { @MainActor in self?.ended(key, sink, ending) }
                cont.yield(silent ? .failed(Self.silentReason) : .done)
                cont.finish()
            }
            let synthesizer = free()
            lines[key] = (sink, synthesizer)
            delegateSinks.set(key, sink)
            sink.watch()
            synthesizer.write(utterance, toBufferCallback: { buf in
                if let pcm = buf as? AVAudioPCMBuffer { sink.received(pcm) }
            }, toMarkerCallback: { markers in
                for m in markers { sink.word(m) }
            })
        }
    }

    /// The synthesizer for a new line: the one kept, unless a line is still
    /// on it -- then a new one, kept from here on.
    private func free() -> AVSpeechSynthesizer {
        if lines.values.contains(where: { $0.synthesizer === synthesizer }) { replaceSynthesizer() }
        return synthesizer
    }

    private func replaceSynthesizer() {
        synthesizer = AVSpeechSynthesizer()
        synthesizer.delegate = self
    }

    /// A line is over: forget it. One that had to be timed out is told to
    /// stop, and its synthesizer is not given the next line.
    private func ended(_ key: ObjectIdentifier, _ sink: Sink, _ ending: RenderEnding) {
        guard let line = lines[key], line.sink === sink else { return }     // cancelled, and forgotten, already
        lastEnding = ending
        lines[key] = nil
        delegateSinks.set(key, nil)
        guard ending == .watchdog else { return }
        line.synthesizer.stopSpeaking(at: .immediate)
        if line.synthesizer === synthesizer { replaceSynthesizer() }
    }

    /// Abandon whatever is rendering (barge-in, shutdown). What was rendering
    /// goes on inside its synthesizer: the next line is not written to it.
    public func cancel() {
        let abandoned = lines.values
        lines.removeAll()
        delegateSinks.removeAll()
        for line in abandoned {
            line.synthesizer.stopSpeaking(at: .immediate)
            line.sink.cancel()
        }
        if abandoned.contains(where: { $0.synthesizer === synthesizer }) { replaceSynthesizer() }
    }

    // MARK: AVSpeechSynthesizerDelegate (render-time markers)

    nonisolated public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeak marker: AVSpeechSynthesisMarker,
                                              utterance: AVSpeechUtterance) {
        delegateSinks.get(ObjectIdentifier(utterance))?.word(marker)
    }

    /// Every word mark of the utterance has been delivered before this (the
    /// same main-thread channel, in order): the stream may end.
    nonisolated public func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        delegateSinks.get(ObjectIdentifier(utterance))?.note(lastBuffer: false)
    }
}
