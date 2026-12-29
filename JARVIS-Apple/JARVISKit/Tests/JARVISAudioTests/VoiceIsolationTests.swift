//  A voice that hangs costs JARVIS its voice, not its ears; and a daemon ends
//  with the JARVIS that started it, wherever it has got to.
//
//  2026-12-27, macOS 27.3.1: the warm-up never returned, the daemon was behind
//  it, and nothing opened the microphone for the whole session. Force-quit,
//  JARVIS left that daemon running: its watch on the parent came after.

import AVFoundation
import CryptoKit
import Foundation
import Testing
@testable import JARVISAudio

/// A voice whose renders the test decides.
@MainActor final class StandInVoice: VoiceRendering {
    enum Act { case hang, silent, speak }
    let catalog = VoiceCatalog(variants: [.init(identifier: "stand-in", name: "Stand-in", language: "en-GB", quality: "default")])
    let hasVoice = true
    var lastEnding: RenderEnding?
    var act: Act
    private var held: [AsyncStream<RenderPiece>.Continuation] = []

    nonisolated init(_ act: Act) { self.act = act }

    func update(policy: RenderCompletionPolicy) {}
    func cancel() { held.forEach { $0.finish() }; held = [] }

    func warm() async -> VoiceWarmth {
        var failure: String?
        for await p in render("Ready.") { if case .failed(let why) = p { failure = why } }
        return VoiceWarmth(seconds: 0.01, failure: failure)
    }

    func render(_ text: String) -> AsyncStream<RenderPiece> {
        let (stream, cont) = AsyncStream<RenderPiece>.makeStream()
        switch act {
        case .hang: held.append(cont)
        case .silent: lastEnding = .watchdog; cont.yield(.failed(SpeechRenderer.silentReason)); cont.finish()
        case .speak:
            let f = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
            let b = AVAudioPCMBuffer(pcmFormat: f, frameCapacity: 2_205)!
            b.frameLength = 2_205
            lastEnding = .quiet
            cont.yield(.format(f)); cont.yield(.buffer(b, renderedAt: HostClock.now)); cont.yield(.done); cont.finish()
        }
        return stream
    }
}

/// Ask until *true* or *seconds* have gone by.
private func until(_ seconds: Double, _ isTrue: @Sendable () async -> Bool) async -> Bool {
    let end = Date().addingTimeInterval(seconds)
    while Date() < end {
        if await isTrue() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return await isTrue()
}

/// Every piece of one line, counted.
@MainActor
private func heard(_ line: AsyncStream<RenderPiece>) async -> (frames: Int, words: Int) {
    var frames = 0, words = 0
    for await piece in line {
        if case .buffer(let b, _) = piece { frames += Int(b.frameLength) }
        if case .word = piece { words += 1 }
    }
    return (frames, words)
}

extension OneAtATime {
@Suite(.serialized) struct VoiceIsolationTests {
    private func daemon(_ voice: StandInVoice) async throws -> AudioDaemon {
        let dir = URL(fileURLWithPath: "/tmp/jav-\(UUID().uuidString.prefix(8))", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let config = AudioDaemonConfig.load(environment: ["JARVIS_AUDIOD_RUNTIME_DIR": dir.path])
        return await AudioDaemon(config: config, mode: .offline, models: .stubs(), key: SymmetricKey(size: .bits256), voice: voice)
    }

    private func captured(_ d: AudioDaemon) async -> Int64 {
        await d.offline?.processed.ring.framesWritten ?? 0
    }

    private func end(_ d: AudioDaemon) async {
        let dir = await d.config.runtimeDirectory
        await d.shutdown(reason: "test over")
        try? FileManager.default.removeItem(at: dir)
    }

    /// (e) The warm-up never returns: the daemon starts, hears, and goes on
    /// hearing.
    @Test(.timeLimit(.minutes(1))) func aHungWarmUpLeavesTheMicrophoneOpen() async throws {
        let d = try await daemon(StandInVoice(.hang))
        let began = Date()
        let starting = Task { try await d.start() }
        #expect(await until(5) { await captured(d) > 4_800 }, "no audio was captured beside a hung voice")
        try await starting.value
        #expect(Date().timeIntervalSince(began) < 5)
        let first = await captured(d)
        #expect(await until(5) { await captured(d) > first + 4_800 }, "capture stopped beside a hung voice")
        #expect(await d.voiceHealth.state == .starting)
        await end(d)
    }

    /// The warm-up gives nothing: said as the voice's trouble, with its
    /// reason, while capture runs; the next line that works clears it.
    @Test(.timeLimit(.minutes(1))) func aSilentVoiceIsDegradedAndRecoversOnTheNextLine() async throws {
        let voice = StandInVoice(.silent)
        let d = try await daemon(voice)
        try await d.start()
        #expect(await until(5) { await d.voiceHealth.state == .degraded })
        #expect(await d.voiceHealth.reason == SpeechRenderer.silentReason)
        #expect(await until(5) { await captured(d) > 4_800 })
        await MainActor.run { voice.act = .speak }
        await d.handle(Wire.Frame(flags: .handshake, seq: 0, jsonData: Data(
            #"{"type": "speak", "request_id": "r1", "text": "Recovered."}"#.utf8)))
        #expect(await until(5) { await d.voiceHealth.state == .ready })
        #expect(await d.voiceHealth.reason == nil)
        #expect(await d.voiceHealth.endedBy == .quiet)
        await end(d)
    }

    /// The first reply can come while the warm-up still renders. Written to the
    /// synthesizer the warm-up is on, it got its audio and not one word mark
    /// (macOS 27.3.1, 8 of 8 measured): a barge-in could not say what was heard.
    @MainActor
    @Test(.timeLimit(.minutes(1))) func aReplyDuringTheWarmUpKeepsItsWords() async throws {
        let voice = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(voice.hasVoice, "Daniel is not installed on this Mac")
        let warming = voice.render("Ready.")                   // what `warm()` writes, not yet read
        let reply = await heard(voice.render("Good evening, sir. The quarterly figures are ready for your review."))
        #expect(reply.frames > 0 && reply.words >= 10, "\(reply)")
        #expect(await heard(warming).frames > 0)
        // The line after them is on a synthesizer that is free again.
        let next = await heard(voice.render("The second line has its words too."))
        #expect(next.frames > 0 && next.words >= 6, "\(next)")
    }

    /// A line given up at its budget is still being rendered by its
    /// synthesizer: the line after it keeps its audio and its words.
    @MainActor
    @Test(.timeLimit(.minutes(1))) func aLineTimedOutLeavesTheNextLineWhole() async throws {
        let voice = SpeechRenderer(name: "Daniel", language: "en-GB", policy: RenderCompletionPolicy(
            postFinishQuiesceSeconds: 0.04, watchdogMinSeconds: 0.001,
            watchdogMinCharactersPerSecond: 1_000_000, watchdogStartupGraceSeconds: 0))
        try #require(voice.hasVoice, "Daniel is not installed on this Mac")
        var last: RenderPiece?
        for await piece in voice.render(String(repeating: "This one is given up at once. ", count: 12)) { last = piece }
        // Given up before any audio came: the line failed, and says so.
        if case .failed(let why)? = last { #expect(why == SpeechRenderer.silentReason) } else {
            Issue.record("a line with no audio ended as \(String(describing: last))")
        }
        #expect(await until(2) { await voice.lastEnding == .watchdog })
        voice.update(policy: .standard)
        let next = await heard(voice.render("This one is heard, every word."))
        #expect(next.frames > 0 && next.words >= 5, "\(next)")
        #expect(await until(2) { await [.quiet, .closed].contains(voice.lastEnding) })
    }

    /// A line abandoned while it renders (a barge-in) goes on rendering inside
    /// its synthesizer: the reply that follows at once keeps its words.
    @MainActor
    @Test(.timeLimit(.minutes(1))) func aReplyRightAfterACancelKeepsItsWords() async throws {
        let voice = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(voice.hasVoice, "Daniel is not installed on this Mac")
        _ = await voice.warm()
        let abandoned = voice.render(String(repeating: "This one is talked over. ", count: 12))
        voice.cancel()
        for await _ in abandoned {}
        let reply = await heard(voice.render("Good evening, sir. The quarterly figures are ready for your review."))
        #expect(reply.frames > 0 && reply.words >= 10, "\(reply)")
    }

    /// The whole way with the Mac's own synthesizer: it warms, and is ready.
    @MainActor
    @Test(.timeLimit(.minutes(1))) func theRealVoiceWarmsOnThisMac() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
        let warmth = await renderer.warm()
        #expect(warmth.failure == nil && warmth.seconds < 5, "\(warmth)")
        #expect(await until(2) { await renderer.lastEnding != nil })
        #expect([.quiet, .closed].contains(renderer.lastEnding), "\(String(describing: renderer.lastEnding))")
    }
}
}

extension OneAtATime {
@Suite struct VoiceHealthTests {
    @Test func whatEachEndingSaysOfTheVoice() {
        var h = VoiceHealth(installed: true), changed: [Bool] = [], states: [VoiceHealth.State] = [], reasons: [String?] = []
        func note(_ did: Bool) { changed.append(did); states.append(h.state); reasons.append(h.reason) }
        #expect(h.state == .starting && VoiceHealth(installed: false).state == .missing)
        note(h.rendered(ending: nil, failure: nil))
        note(h.rendered(ending: .cancelled, failure: nil))                    // cut short: proves nothing
        note(h.warmed(VoiceWarmth(seconds: 0.5, failure: nil), ending: .quiet))
        note(h.rendered(ending: .quiet, failure: nil))                        // nothing new to say
        note(h.rendered(ending: .watchdog, failure: nil))
        note(h.rendered(ending: .watchdog, failure: "synthesizer_silent"))
        note(h.rendered(ending: .closed, failure: nil))
        #expect(changed == [false, true, true, false, true, true, true])
        #expect(states == [.starting, .starting, .ready, .ready, .degraded, .degraded, .ready])
        #expect(reasons == [nil, nil, nil, nil, VoiceHealth.noEnd, "synthesizer_silent", nil])
        #expect(h.warmMs == 500)
    }
}
}

extension OneAtATime {
/// A line that turned out to have no audio, on the offline room's player.
@Suite(.serialized) struct SilentLineTests {
    @Test(.timeLimit(.minutes(1))) func aLineWithNoAudioDoesNotHoldBackTheNext() async throws {
        let q = DispatchQueue(label: "test.silent-line")
        let room = try q.sync { try OfflineGraph(queue: q, rate: 48_000) }
        let mouth = q.sync { Mouth(surface: room.playback, queue: q, referenceTailSeconds: 0.1) }
        let f = AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)!
        let b = AVAudioPCMBuffer(pcmFormat: f, frameCapacity: 2_205)!
        b.frameLength = 2_205
        q.sync {
            mouth.finishRender(mouth.enqueue(requestId: "silent", text: "..."))
            let failed = mouth.enqueue(requestId: "failed", text: "x")
            mouth.drop(failed, reason: SpeechRenderer.silentReason)
            mouth.drop(failed, reason: "reported twice")
            let spoken = mouth.enqueue(requestId: "spoken", text: "Yes.")
            try? mouth.add(format: f, to: spoken)
            mouth.add(buffer: b, to: spoken)
            mouth.finishRender(spoken)
        }
        var said: [String] = []
        let pump = Task { while !Task.isCancelled { q.sync { room.renderQuantum(); mouth.poll() }; try? await Task.sleep(for: .milliseconds(1)) } }
        for await e in mouth.eventStream {
            switch e {
            case .dropped(let id, let why): said.append("\(id) dropped: \(why)")
            case .finished(let id, _): said.append("\(id) finished")
            default: break
            }
            if said.count == 3 { break }
        }
        pump.cancel()
        q.sync { room.stopPump() }
        #expect(said == ["silent dropped: no_audio", "failed dropped: synthesizer_silent", "spoken finished"])
    }
}
}
