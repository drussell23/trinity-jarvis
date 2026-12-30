//  Daniel's word marks arrive through the synthesizer's delegate, his buffers
//  through its buffer callback: two channels, and under load the marks' can
//  lag behind. The render stream ends only when the last buffer is out AND
//  the delegate has said the utterance finished (after its every mark): ended
//  at the last buffer, late marks were dropped -- under a loaded test run a
//  line came out with no words, and a stop could not say what was heard.

import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite(.serialized) struct RenderWordMarksTests {
    static let text = "Good evening, sir. The quarterly figures are ready for your review."

    /// A word mark that comes after the last buffer -- the delegate's channel
    /// lagging behind the buffers' -- and before the synthesizer says it
    /// finished is still in the line. Ended at the last buffer, it was dropped
    /// (under load, whole lines came out with no words).
    @Test func aWordMarkAfterTheLastBufferIsStillInTheLine() async throws {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        let sink = SpeechRenderer.Sink(cont)
        sink.onComplete = { cont.yield(.done); cont.finish() }
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 2_205)!
        b.frameLength = 2_205
        let end = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1)!
        end.frameLength = 0
        // As the synthesizer's buffer callback delivers them: the audio, then
        // the empty end -- twice.
        sink.received(b)
        sink.received(end)
        sink.received(end)                                             // every buffer is out...
        sink.word(AVSpeechSynthesisMarker(wordRange: NSRange(location: 0, length: 4), atByteSampleOffset: 0))
        sink.word(AVSpeechSynthesisMarker(wordRange: NSRange(location: 5, length: 7), atByteSampleOffset: 1_000))
        sink.note(lastBuffer: false)                                   // ...then the marks, then the finish
        var pieces: [String] = []
        for await p in stream {
            switch p {
            case .format: pieces.append("format")
            case .buffer: pieces.append("buffer")
            case .word(let w): pieces.append("word \(w.location)")
            case .done: pieces.append("done")
            default: break
            }
        }
        #expect(pieces == ["format", "buffer", "word 0", "word 5", "done"])
    }

    /// The synthesizer delivers the empty last buffer twice: one after the
    /// finish still ends the line only once.
    @Test func aLastBufferAfterTheFinishEndsNothingAgain() async throws {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        let sink = SpeechRenderer.Sink(cont)
        var ended = 0
        sink.onComplete = { ended += 1; cont.yield(.done); cont.finish() }
        sink.note(lastBuffer: true)
        sink.note(lastBuffer: false)
        sink.note(lastBuffer: true)
        for await _ in stream {}
        #expect(ended == 1)
    }

    /// The real renderer: every word of the line, and the line ends as soon as
    /// the synthesizer says it finished -- not a line's length after its last
    /// buffer (that bound is only for a finish that never comes).
    @MainActor
    @Test(.timeLimit(.minutes(1))) func aRenderEndsWithEveryWordAsSoonAsTheSynthesizerFinishes() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
        var words = 0, frames = 0, rate = 0.0
        var lastBufferAt = Date(), doneAt = Date()
        for await p in renderer.render(Self.text) {
            switch p {
            case .format(let f): rate = f.sampleRate
            case .buffer(let b, _): frames += Int(b.frameLength); lastBufferAt = Date()
            case .word: words += 1
            case .done: doneAt = Date()
            default: break
            }
        }
        let seconds = Double(frames) / rate
        #expect(words >= 10, "\(words) words")
        #expect(doneAt.timeIntervalSince(lastBufferAt) < seconds / 2,
                "ended \(doneAt.timeIntervalSince(lastBufferAt)) s after its last buffer, of \(seconds) s of audio")
    }

    /// A synthesizer that never says it finished must not hold speech: past
    /// its last buffer, the line ends within its own length (the next line
    /// could not have started playing sooner), once.
    @Test(.timeLimit(.minutes(1))) func aLineWhoseFinishNeverComesEndsWithinItsOwnLength() async throws {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        let sink = SpeechRenderer.Sink(cont)
        sink.onComplete = { cont.yield(.done); cont.finish() }
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 4_410)!
        b.frameLength = 4_410                                          // 0.2 s
        sink.noteBuffer(b)
        let began = Date()
        sink.note(lastBuffer: true)
        sink.note(lastBuffer: true)                                    // delivered twice, as the synthesizer does
        var done = 0
        for await p in stream { if case .done = p { done += 1 } }
        let took = Date().timeIntervalSince(began)
        #expect(done == 1 && took >= 0.19 && took < 1.0, "\(done) ends after \(took) s")
    }

    /// The finish arriving first ends the line at once; the bound later
    /// finds it already ended.
    @Test func aLineWhoseFinishComesEndsAtOnceAndOnce() async throws {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        let sink = SpeechRenderer.Sink(cont)
        var ended = 0
        sink.onComplete = { ended += 1; cont.yield(.done); cont.finish() }
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 2_205)!
        b.frameLength = 2_205                                          // 0.1 s
        sink.noteBuffer(b)
        let began = Date()
        sink.note(lastBuffer: true)
        sink.note(lastBuffer: false)                                   // didFinish
        for await _ in stream {}
        #expect(Date().timeIntervalSince(began) < 0.05)
        try await Task.sleep(for: .milliseconds(300))                  // past the bound: nothing more happens
        #expect(ended == 1)
    }
}
}
