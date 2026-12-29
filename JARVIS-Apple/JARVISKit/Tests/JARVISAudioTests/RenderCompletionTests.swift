//  When a rendered line is over (RenderCompletion.swift), on a clock the tests
//  hold: macOS 27.3.1 stopped sending the closing buffer, a renderer that
//  waited for it never ended a line, and the microphone was behind that wait.

import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

private let policy = RenderCompletionPolicy(postFinishQuiesceSeconds: 0.04, watchdogMinSeconds: 8,
                                            watchdogMinCharactersPerSecond: 20, watchdogStartupGraceSeconds: 5)

extension OneAtATime {
@Suite struct RenderCompletionTests {
    private func line(_ characters: Int = 6) -> RenderCompletion {
        RenderCompletion(characters: characters, policy: policy, startedAt: 100)
    }

    /// What the line said at each of *times*, asked in that order.
    private func asked(_ l: inout RenderCompletion, _ times: Double...) -> [RenderEnding?] {
        times.map { l.settle(at: $0) }
    }

    /// (a) What macOS 27.3.1 does: the finish, and no closing buffer.
    @Test func aFinishWithNoClosingBufferEndsTheLineAfterTheQuiet() {
        var l = line()
        l.audio(seconds: 0.6, at: 100.40)
        l.finished(at: 100.41)
        #expect(abs(l.due.at - 100.45) < 1e-9)
        let said = asked(&l, 100.44, 100.46)
        #expect(said == [nil, .quiet])
    }

    /// (b) What macOS 26 did, in either order: at once, and only once.
    @Test func bothSignalsEndTheLineAtOnceAndOnce() {
        for finishFirst in [true, false] {
            var l = line()
            l.audio(seconds: 0.6, at: 100.40)
            if finishFirst { l.finished(at: 100.41); l.closed(at: 100.42) } else { l.closed(at: 100.41); l.finished(at: 100.42) }
            let said = asked(&l, 100.42)
            l.closed(at: 100.43)                                       // it comes twice
            l.finished(at: 100.44)
            let after = asked(&l, 100.45, 200), cancelled = l.cancel()
            #expect(said == [.closed] && after == [nil, nil])
            #expect(l.ending == .closed && !cancelled)
        }
    }

    /// (c) Neither: the budget comes from the line's own length.
    @Test func neitherSignalEndsTheLineAtABudgetMadeFromItsLength() {
        #expect(policy.budget(characters: 6) == 8)                     // a one-word warm-up: the least
        #expect(policy.budget(characters: 600) == 35)                  // a long reply: 600 / 20 + 5
        var short = line(6), long = line(600)
        let shortSaid = asked(&short, 107.9, 108)
        long.audio(seconds: 36, at: 134.9)
        let longSaid = asked(&long, 134.95, 135)
        #expect(shortSaid == [nil, .watchdog] && longSaid == [nil, .watchdog])
    }

    /// (d) Audio still on its way when the finish came: the quiet starts again.
    @Test func aBufferAfterTheFinishStartsTheQuietAgain() {
        var l = line()
        l.audio(seconds: 0.6, at: 100.40)
        l.finished(at: 100.41)
        l.audio(seconds: 0.1, at: 100.44)
        let first = asked(&l, 100.46)                                  // when it would have ended without it
        l.audio(seconds: 0.1, at: 100.47)
        let then = asked(&l, 100.50, 100.52)
        #expect(first == [nil] && then == [nil, .quiet])
        #expect(abs(l.audioSeconds - 0.8) < 1e-9)
    }

    /// Audio that never stops coming cannot restart the quiet for ever.
    @Test func endlessAudioStillEndsAtTheBudget() {
        var l = line(), t = 100.0, ended: RenderEnding?
        l.finished(at: t)
        while ended == nil, t < 200 { t += 0.01; l.audio(seconds: 0.01, at: t); ended = l.settle(at: t) }
        #expect(ended == .watchdog && t < 108.02)
    }

    @Test func aClosingBufferAloneWaitsTheLinesOwnLengthAtMost() {
        var l = line()
        l.audio(seconds: 0.6, at: 100.40)
        l.closed(at: 100.41)
        let said = asked(&l, 101.0, 101.02)
        #expect(said == [nil, .unfinished])
    }

    @Test func aCancelledLineIsOver() {
        var l = line()
        let first = l.cancel(), again = l.cancel()
        l.finished(at: 100.1)
        let after = asked(&l, 200)
        #expect(first && !again && l.ending == .cancelled && after == [nil])
    }
}
}

extension OneAtATime {
/// The same, through the sink the synthesizer's callbacks reach: real waits,
/// the stream a caller reads.
@Suite struct SinkEndTests {
    private static let format = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!

    private func buffer(_ frames: AVAudioFrameCount) -> AVAudioPCMBuffer {
        let b = AVAudioPCMBuffer(pcmFormat: Self.format, frameCapacity: max(1, frames))!
        b.frameLength = frames
        return b
    }

    private func sink(_ characters: Int = 6, _ p: RenderCompletionPolicy = policy)
        -> (AsyncStream<RenderPiece>, SpeechRenderer.Sink) {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        let s = SpeechRenderer.Sink(cont, characters: characters, policy: p)
        s.onComplete = { cont.yield(.done); cont.finish() }
        return (stream, s)
    }

    private func read(_ stream: AsyncStream<RenderPiece>) async -> (frames: Int, ends: Int) {
        var frames = 0, ends = 0
        for await p in stream {
            if case .buffer(let b, _) = p { frames += Int(b.frameLength) }
            if case .done = p { ends += 1 }
        }
        return (frames, ends)
    }

    /// (a) The hang of 2026-12-27, with the calls the synthesizer makes.
    @Test(.timeLimit(.minutes(1))) func aFinishAloneEndsTheStream() async {
        let (stream, s) = sink()
        s.received(buffer(2_205))
        let began = Date()
        s.note(lastBuffer: false)
        let got = await read(stream)
        #expect(got == (2_205, 1) && s.ending == .quiet)
        #expect(Date().timeIntervalSince(began) < 1)
    }

    /// (d) Nothing said after the finish is lost from the stream's end.
    @Test(.timeLimit(.minutes(1))) func aBufferRightAfterTheFinishIsInTheLine() async {
        // The two calls one after the other, and a quiet far longer than a
        // loaded machine puts between them: no timer decides this test.
        let slow = RenderCompletionPolicy(postFinishQuiesceSeconds: 2, watchdogMinSeconds: 30,
                                          watchdogMinCharactersPerSecond: 20, watchdogStartupGraceSeconds: 5)
        let (stream, s) = sink(6, slow)
        s.received(buffer(2_205))
        s.note(lastBuffer: false)
        s.received(buffer(441))
        let got = await read(stream)
        #expect(got == (2_646, 1))
    }

    /// (c) Neither signal: the stream ends at its budget, having been watched.
    @Test(.timeLimit(.minutes(1))) func aSilentSynthesizerEndsAtItsBudget() async {
        let quick = RenderCompletionPolicy(postFinishQuiesceSeconds: 0.04, watchdogMinSeconds: 0.2,
                                           watchdogMinCharactersPerSecond: 1_000, watchdogStartupGraceSeconds: 0.1)
        let (stream, s) = sink(6, quick)
        s.watch()
        let got = await read(stream)
        #expect(got == (0, 1) && s.ending == .watchdog && s.silent)
    }

    /// (b) Every signal at once, from many threads: one end.
    @Test(.timeLimit(.minutes(1))) func signalsFromEveryThreadEndTheLineOnce() async {
        for _ in 0..<200 {
            let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
            let s = SpeechRenderer.Sink(cont, characters: 6, policy: policy)
            let ends = Counter()
            s.onComplete = { ends.add(); cont.yield(.done); cont.finish() }
            DispatchQueue.concurrentPerform(iterations: 8) { i in
                if i == 7 { s.cancel() } else { s.note(lastBuffer: i % 2 == 0) }
            }
            _ = await read(stream)
            #expect(ends.count == 1)
        }
    }

    @Test func aCancelledLineEndsNow() async {
        let (stream, s) = sink()
        s.watch()
        s.received(buffer(2_205))
        s.cancel()
        s.note(lastBuffer: false)
        let got = await read(stream)
        #expect(got == (2_205, 1) && s.ending == .cancelled)
    }
}
}

final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    var count: Int { lock.withLock { n } }
    func add() { lock.withLock { n += 1 } }
}

extension OneAtATime {
@Suite struct AudioSpeechSettingsTests {
    @Test func thePolicysNamesAreReadAndABadOneIsSaid() {
        let c = AudioDaemonConfig.load(environment: [
            "JARVIS_AUDIOD_TTS_POST_FINISH_QUIESCE_MS": "70", "JARVIS_AUDIOD_TTS_WATCHDOG_MIN_S": "3",
            "JARVIS_AUDIOD_TTS_WATCHDOG_MIN_CHARS_PER_S": "0", "JARVIS_AUDIOD_TTS_WATCHDOG_STARTUP_GRACE_S": "2",
            "JARVIS_AUDIOD_PARENT_EXIT_DEADLINE_MS": "10"])
        #expect(c.renderCompletion == RenderCompletionPolicy(
            postFinishQuiesceSeconds: 0.07, watchdogMinSeconds: 3,
            watchdogMinCharactersPerSecond: RenderCompletionPolicy.standard.watchdogMinCharactersPerSecond,
            watchdogStartupGraceSeconds: 2))
        #expect(c.parentExitDeadlineMs == 10)
        #expect(c.rejected == ["JARVIS_AUDIOD_TTS_WATCHDOG_MIN_CHARS_PER_S=0"])
    }
}
}
