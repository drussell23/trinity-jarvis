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

/// Renders utterances with Daniel into PCM. Main-actor bound: the
/// synthesizer's delegate callbacks are delivered on the main thread.
@MainActor
public final class SpeechRenderer: NSObject, AVSpeechSynthesizerDelegate {
    private let synthesizer = AVSpeechSynthesizer()
    private var voice: AVSpeechSynthesisVoice?
    public private(set) var catalog: VoiceCatalog
    /// Per-utterance sinks, keyed by the utterance object.
    private var sinks: [ObjectIdentifier: Sink] = [:]

    /// The synthesizer calls back on threads it chooses (buffers and markers
    /// may arrive on different ones), so the little state a sink keeps is
    /// guarded. Not a render thread: a lock is fine here.
    final class Sink: @unchecked Sendable {
        let cont: AsyncStream<RenderPiece>.Continuation
        private let lock = NSLock()
        private var bytesPerFrame = 4
        private var seen = Set<Int64>()
        private var sentFormat = false
        /// The stream ends once BOTH the synthesizer has handed over its last
        /// buffer (through its buffer callback, and twice, as measured) AND its
        /// delegate has said the utterance finished -- on the delegate's own
        /// channel, after every word mark it delivers. The two channels are
        /// not ordered with each other: ended at the last buffer alone, marks
        /// lagging on the delegate's were dropped -- under a loaded run, lines
        /// came out with no words, and a stop could not say what was heard
        /// (2026-11-26).
        private var lastBuffer = false, finished = false, completed = false
        /// The line's audio so far, to bound the wait for the delegate.
        private var frames: Int64 = 0
        private var rate: Double = 0
        /// Ends the stream and lets the sink go (set once, by `render`).
        var onComplete: (() -> Void)?
        init(_ c: AsyncStream<RenderPiece>.Continuation) { cont = c }

        /// The last buffer (`buffer: true`) or the delegate's finish arrived;
        /// the stream completes on whichever comes second, once.
        /// One buffer from the synthesizer's buffer callback: its format the
        /// first time, then its audio -- or, empty, the end of its audio.
        func received(_ pcm: AVAudioPCMBuffer) {
            if noteFormat(pcm.format) { cont.yield(.format(pcm.format)) }
            if pcm.frameLength == 0 {
                note(lastBuffer: true)
            } else {
                noteBuffer(pcm)
                cont.yield(.buffer(pcm, renderedAt: HostClock.now))
            }
        }

        func noteBuffer(_ b: AVAudioPCMBuffer) {
            lock.lock(); frames += Int64(b.frameLength); rate = b.format.sampleRate; lock.unlock()
        }

        func note(lastBuffer buffer: Bool) {
            lock.lock()
            let first = buffer && !lastBuffer
            if buffer { lastBuffer = true } else { finished = true }
            let complete = lastBuffer && finished && !completed
            if complete { completed = true }
            let done = onComplete
            let seconds = rate > 0 ? Double(frames) / rate : 0
            let waiting = first && !finished
            lock.unlock()
            if complete { done?() }
            if waiting {
                // Bounded by the line itself: the next line cannot start
                // playing before this one has played, so waiting up to its own
                // length for the delegate costs nothing that is heard. A
                // delegate that never says it finished does not hold speech.
                DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { [weak self] in
                    self?.lapse()
                }
            }
        }

        private func lapse() {
            lock.lock()
            let complete = !completed
            if complete { completed = true }
            let done = onComplete
            lock.unlock()
            if complete {
                FileHandle.standardError.write(Data("[SpeechRenderer] the synthesizer never said it finished: the line ends without its later word marks\n".utf8))
                done?()
            }
        }

        /// True the first time only.
        func noteFormat(_ f: AVAudioFormat) -> Bool {
            lock.lock(); defer { lock.unlock() }
            guard !sentFormat else { return false }
            sentFormat = true
            bytesPerFrame = Int(f.streamDescription.pointee.mBytesPerFrame)
            return true
        }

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

    public init(name: String, language: String) {
        catalog = VoiceCatalog.discover(name: name, language: language)
        super.init()
        synthesizer.delegate = self
        if let id = catalog.best?.identifier { voice = AVSpeechSynthesisVoice(identifier: id) }
    }

    public var hasVoice: Bool { voice != nil }

    /// Pay the first-call cost (~0.6 s measured) before anyone is waiting.
    /// Renders a short phrase to a buffer and discards it; nothing is played.
    public func warm() async -> Double {
        let t0 = HostClock.now
        for await piece in render("Ready.") { if case .done = piece { break }; if case .failed = piece { break } }
        return HostClock.seconds(from: t0, to: HostClock.now)
    }

    /// Render `text`. The stream yields the PCM format, buffers and word marks
    /// as the synthesizer produces them, then `.done`.
    public func render(_ text: String) -> AsyncStream<RenderPiece> {
        AsyncStream { cont in
            guard let voice else {
                cont.yield(.failed("voice not installed")); cont.finish(); return
            }
            let utterance = AVSpeechUtterance(string: text)
            utterance.voice = voice
            let sink = Sink(cont)
            let key = ObjectIdentifier(utterance)
            let table = delegateSinks
            sink.onComplete = { [weak self] in
                cont.yield(.done); cont.finish()
                table.set(key, nil)
                Task { @MainActor in self?.sinks[key] = nil }
            }
            sinks[key] = sink
            delegateSinks.set(key, sink)
            synthesizer.write(utterance, toBufferCallback: { buf in
                if let pcm = buf as? AVAudioPCMBuffer { sink.received(pcm) }
            }, toMarkerCallback: { markers in
                for m in markers { sink.word(m) }
            })
        }
    }

    /// Abandon whatever is rendering (barge-in, shutdown).
    public func cancel() {
        synthesizer.stopSpeaking(at: .immediate)
        for (_, s) in sinks { s.cont.yield(.done); s.cont.finish() }
        sinks.removeAll()
        delegateSinks.removeAll()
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
