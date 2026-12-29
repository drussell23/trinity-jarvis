//  Word tracking, the stop path and the listening pipeline, on the offline
//  graph: Daniel rendered by the real synthesizer into the real player node,
//  a simulated room, nothing on a speaker, no microphone.

@preconcurrency import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
/// The mixer → output connection is made with a FRESH standard format built
/// from the hardware's rate and channel count: under voice processing the
/// implicit connection (which uses the output node's reported format object)
/// fails `kAUInitialize` with -10875 on macOS 26.6.2 (measured on the
/// operator's Mac). VPIO itself cannot run in a test, so the construction is
/// pinned here.
@Suite struct MixerToOutputTests {
    @Test func theFormatIsBuiltFreshFromTheHardwareNumbers() throws {
        // A reported-style format: same numbers, but an explicit channel
        // layout and interleaving — the kind of object that was rejected.
        var acl = AudioChannelLayout()
        acl.mChannelLayoutTag = kAudioChannelLayoutTag_AAC_Quadraphonic
        let layout = AVAudioChannelLayout(layout: &acl)
        let reported = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48_000, interleaved: true,
                                     channelLayout: layout)
        let fresh = try #require(AudioGraph.mixerToOutputFormat(hardware: reported))
        #expect(fresh.sampleRate == 48_000)
        #expect(fresh.channelCount == reported.channelCount)
        #expect(fresh.commonFormat == .pcmFormatFloat32 && !fresh.isInterleaved)
        #expect(fresh !== reported)
        #expect(fresh.channelLayout?.layoutTag == kAudioChannelLayoutTag_DiscreteInOrder | 4)  // not the reported layout
        // The MacBook case (2 ch 48 kHz deinterleaved reported): the fresh
        // standard stereo format, as verified on the operator's Mac.
        let stereo = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2)!
        let s2 = try #require(AudioGraph.mixerToOutputFormat(hardware: stereo))
        #expect(s2 == AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 2)! && s2 !== stereo)
        let mono = AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 1)!
        #expect(AudioGraph.mixerToOutputFormat(hardware: mono)?.channelCount == 1)
    }

    @Test func theGraphConnectsTheMixerExplicitly() throws {
        let q = DispatchQueue(label: "test.mixer")
        let g = try q.sync { try OfflineGraph(queue: q, rate: 48_000) }
        let hw = g.engine.outputNode.outputFormat(forBus: 0)
        let connected = g.engine.outputNode.inputFormat(forBus: 0)
        #expect(connected == AudioGraph.mixerToOutputFormat(hardware: hw)!)
        let points = g.engine.inputConnectionPoint(for: g.engine.outputNode, inputBus: 0)
        #expect(points?.node === g.engine.mainMixerNode)
        q.sync { g.stopPump() }
    }
}
}

extension OneAtATime {
/// The input device is reported by its Core Audio UID and transport (the
/// acoustic domain voiceprint evidence is keyed by), not only its name.
@Suite struct CaptureDeviceTests {
    @Test func theGraphFormatCarriesTheDeviceUIDAndTransport() throws {
        let f = GraphFormat(processedRate: 48_000, rawRate: 48_000, inputChannels: 1, maxFramesPerCallback: 480,
                            inputDevice: "MacBook Pro Microphone", outputDevice: "MacBook Pro Speakers",
                            inputDeviceUID: "BuiltInMicrophoneDevice", inputTransport: "built_in")
        let o = try #require(try JSONSerialization.jsonObject(with: JSONEncoder().encode(f)) as? [String: Any])
        #expect(o["input_device_uid"] as? String == "BuiltInMicrophoneDevice")
        #expect(o["input_transport"] as? String == "built_in")
        #expect(o["input_device"] as? String == "MacBook Pro Microphone")
    }

    @Test func transportsAreNamedFromCoreAudiosCodes() {
        #expect(AudioDevices.transportName(kAudioDeviceTransportTypeBuiltIn) == "built_in")
        #expect(AudioDevices.transportName(kAudioDeviceTransportTypeBluetooth) == "bluetooth")
        #expect(AudioDevices.transportName(kAudioDeviceTransportTypeContinuityCaptureWireless) == "continuity")
        #expect(AudioDevices.transportName(kAudioDeviceTransportTypeUSB) == "usb")
        #expect(AudioDevices.transportName(0) == "unknown")
        #expect(AudioDevices.transportName(0x7a7a7a7a) == "other")
    }

    @Test func everyListedDeviceHasAUIDAndATransport() {
        for d in AudioDevices.all() where d.inputChannels > 0 || d.outputChannels > 0 {
            #expect(!d.uid.isEmpty, "\(d.name) has no UID")
            #expect(!d.transport.isEmpty)
        }
    }
}
}

extension OneAtATime {
@Suite struct WordTimelineTests {
    func fmt() -> AVAudioFormat { AVAudioFormat(standardFormatWithSampleRate: 22_050, channels: 1)! }

    func buffer(_ n: Int) -> AVAudioPCMBuffer {
        let b = AVAudioPCMBuffer(pcmFormat: fmt(), frameCapacity: AVAudioFrameCount(n))!
        b.frameLength = AVAudioFrameCount(n)
        for i in 0..<n { b.floatChannelData![0][i] = 0.1 }
        return b
    }

    @Test func heardMapsThroughStarvationGaps() {
        let t = UtteranceTrack(requestId: "r", text: "Café über alles, sir.")
        t.setRate(22_050)
        // words at utterance frames 0, 1000, 2500, 4000
        for (f, loc, len) in [(0, 0, 4), (1000, 5, 4), (2500, 10, 6), (4000, 17, 4)] {
            t.add(word: WordMark(frame: f, location: loc, length: len))
        }
        t.append(buffer(2000), atPlayerFrame: 100)
        t.append(buffer(3000), atPlayerFrame: 5000)           // starved: a gap 2100…5000
        t.renderDone = true
        #expect(t.utteranceFrame(atPlayerFrame: 50) == nil)
        #expect(t.utteranceFrame(atPlayerFrame: 1100) == 1000)
        #expect(t.utteranceFrame(atPlayerFrame: 3000) == 2000)  // in the gap: what had played
        #expect(t.utteranceFrame(atPlayerFrame: 5600) == 2600)
        let h = t.heard(atUtteranceFrame: 2600)
        #expect(h.wordIndex == 2 && h.completeWordIndex == 1)
        #expect(h.heardText == "Café über alles,")
        #expect(h.heardCharEnd == 16)                          // Unicode scalars, as Python counts
        #expect(t.heard(atUtteranceFrame: -1).heardText.isEmpty)
        #expect(t.heard(atUtteranceFrame: 9_999).completeWordIndex == 3)
    }
}
}

/// Drives an OfflineGraph by hand with a simulated host clock.
final class Harness: @unchecked Sendable {
    let q = DispatchQueue(label: "test.control")
    let g: OfflineGraph
    let mouth: Mouth
    var host: UInt64

    init(voice: RoomVoice = SilentRoom(), ringSeconds: Double = 30) throws {
        let queue = q
        g = try queue.sync { try OfflineGraph(queue: queue, ringSeconds: ringSeconds, voice: voice) }
        mouth = Mouth(surface: g.playback, queue: q, referenceTailSeconds: 0.5)
        host = HostClock.now
    }

    func render(seconds: Double) {
        let n = Int(seconds * g.rate) / g.quantum
        q.sync {
            for _ in 0..<n {
                g.renderQuantum(hostTime: host)
                host = HostClock.add(seconds: Double(g.quantum) / g.rate, to: host)
                mouth.poll()
            }
        }
    }

    /// Render `text` with Daniel and schedule it (as AudioDaemon.pumpSpeech does).
    @MainActor
    func speak(_ renderer: SpeechRenderer, _ text: String, id: String) async -> UtteranceTrack {
        let m = mouth, qq = q
        let track = qq.sync { m.enqueue(requestId: id, text: text) }
        for await piece in renderer.render(text) {
            switch piece {
            case .format(let f): qq.sync { try? m.add(format: f, to: track) }
            case .buffer(let b, let at): qq.sync { m.add(buffer: b, to: track, renderedAt: at) }
            case .word(let w): qq.sync { m.add(word: w, to: track) }
            case .done: qq.sync { m.finishRender(track) }
            case .failed: break
            }
        }
        return track
    }

    /// JARVIS's voice as a plain tone through the mouth -- the same playback
    /// path as `speak`, without rendering speech (no synthesizer to share).
    func voiceTone(seconds: Double, id: String, rate: Double = 22_050) -> UtteranceTrack {
        let m = mouth
        return q.sync {
            let track = m.enqueue(requestId: id, text: "tone")
            let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)!
            try? m.add(format: format, to: track)
            let n = AVAudioFrameCount(seconds * rate)
            let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: n)!
            buffer.frameLength = n
            let d = buffer.floatChannelData![0]
            for i in 0..<Int(n) { d[i] = 0.3 * Float(sin(2 * Double.pi * 180 * Double(i) / rate)) }
            m.add(buffer: buffer, to: track)
            m.finishRender(track)
            return track
        }
    }
}

extension OneAtATime {
@Suite(.serialized) struct MouthTests {
    /// "Was he audible since t?" -- answered from his own playback, in O(1):
    /// yes over what he played, no once he has been silent since t.
    @Test func itSaysWhetherDanielWasAudibleSinceAMoment() async throws {
        let h = try Harness()
        let before = h.q.sync { h.host }
        _ = h.voiceTone(seconds: 0.5, id: "a")
        h.render(seconds: 0.3)
        #expect(h.q.sync { h.mouth.audible(since: before) })                  // playing
        // A moment past his last render is still his while he plays on.
        #expect(h.q.sync { h.mouth.audible(since: HostClock.add(seconds: 0.05, to: h.host)) })
        h.render(seconds: 1.5)                                               // played out, and past it
        let after = h.q.sync { h.host }
        h.render(seconds: 0.2)
        #expect(h.q.sync { h.mouth.audible(since: before) })                  // he WAS audible since then
        #expect(!h.q.sync { h.mouth.audible(since: after) })                  // and silent since this
    }

    @MainActor
    @Test func stopReportsTheWordsHeardAndIsImmediate() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice, "Daniel is not installed on this Mac")
        let h = try Harness()
        let text = "Good evening, sir. The quarterly figures are ready for your review."
        let track = await h.speak(renderer, text, id: "r1")
        #expect(track.words.count >= 10)
        h.render(seconds: 1.2)
        let audible = h.q.sync { h.mouth.isAudible }
        #expect(audible)
        let report = h.q.sync { h.mouth.stop(reason: "test", requestedAt: HostClock.now) }
        let heard = try #require(report.heard)
        #expect(!heard.heardText.isEmpty && text.hasPrefix(heard.heardText))
        #expect(heard.heardText.count < text.count)
        #expect(report.stopLatencyMs < 5)
        // After the stop the engine renders silence: nothing more is heard.
        h.render(seconds: 0.2)
        let after = h.q.sync { h.g.playback.isPlaying }
        #expect(!after)
        // Heard position is monotone with time: a later stop hears more.
        let h2 = try Harness()
        _ = await h2.speak(renderer, text, id: "r2")
        h2.render(seconds: 2.2)
        let later = h2.q.sync { h2.mouth.stop(reason: "test", requestedAt: HostClock.now) }
        #expect((later.heard?.heardText.count ?? 0) > heard.heardText.count)
    }

    @MainActor
    @Test func pauseFreezesWhatWasHeardAndResumeContinues() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let h = try Harness()
        _ = await h.speak(renderer, "One two three four five six seven eight nine ten.", id: "p")
        h.render(seconds: 0.8)
        h.q.sync { h.mouth.pause() }
        h.render(seconds: 1.0)                                  // paused: time passes, nothing plays
        let r = h.q.sync { h.mouth.stop(reason: "barge_in", requestedAt: HostClock.now) }
        let heard = try #require(r.heard)
        #expect(heard.heardText.split(separator: " ").count <= 4)   // ~0.8 s of speech, not 1.8 s
        #expect(!heard.heardText.isEmpty)
    }

    /// A tone buffer in the player's format (no synthesis needed).
    static func tone(_ seconds: Double, rate: Double = 48_000) -> AVAudioPCMBuffer {
        let fmt = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)!
        let n = AVAudioFrameCount(seconds * rate)
        let b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: n)!
        b.frameLength = n
        for i in 0..<Int(n) { b.floatChannelData![0][i] = 0.1 * Float(sin(2 * .pi * 220 * Double(i) / rate)) }
        return b
    }

    final class Finished: @unchecked Sendable {
        private let lock = NSLock()
        private var got: [String: PlaybackQuality] = [:]
        func add(_ id: String, _ q: PlaybackQuality) { lock.withLock { got[id] = q } }
        var all: [String: PlaybackQuality] { lock.withLock { got } }
    }

    func finished(_ m: Mouth, _ h: Harness, seconds: Double) -> [String: PlaybackQuality] {
        let box = Finished()
        let task = Task { for await e in m.eventStream { if case .finished(let id, let q) = e { box.add(id, q) } } }
        h.render(seconds: seconds)
        h.q.sync { m.poll() }
        Thread.sleep(forTimeInterval: 0.05)
        task.cancel()
        return box.all
    }

    /// The operator heard JARVIS stop and start mid-sentence on 2026-11-09
    /// (renders arriving late under memory pressure), and nothing recorded it.
    /// A buffer that reaches the player after the audio before it played out
    /// is a gap, counted with its length; buffers in time are not.
    @Test func aRenderThatArrivesLateIsAPlaybackGap() throws {
        let h = try Harness()
        let m = h.mouth
        let t = h.q.sync { m.enqueue(requestId: "late", text: "x") }
        try h.q.sync { try m.add(format: Self.tone(0.01).format, to: t) }
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t) }
        h.render(seconds: 0.5)                               // the player runs past the first buffer
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t); m.finishRender(t) }
        let q = try #require(finished(m, h, seconds: 0.6)["late"])
        #expect(q.gaps == 1 && q.gapMs > 200 && q.gapMs < 400)
        #expect(q.playedMs > 390 && q.playedMs < 410)

        let h2 = try Harness()
        let m2 = h2.mouth
        let t2 = h2.q.sync { m2.enqueue(requestId: "smooth", text: "x") }
        try h2.q.sync { try m2.add(format: Self.tone(0.01).format, to: t2) }
        h2.q.sync { m2.add(buffer: Self.tone(0.2), to: t2); m2.add(buffer: Self.tone(0.2), to: t2); m2.finishRender(t2) }
        #expect(finished(m2, h2, seconds: 0.8)["smooth"]?.gaps == 0)
    }

    /// A gap is split by what caused it: the part the buffer spent WAITING to
    /// be scheduled after it was rendered (the queue), and the part it was
    /// rendered late (the synthesizer). Had it been scheduled the moment it
    /// was rendered, the queued part would not have been silence.
    @Test func aGapIsSplitIntoTheQueuesWaitAndTheRendersLateness() throws {
        // What one gap reports, and how long really passed (seconds) between
        // the "rendered" moment and the mouth reading its clock: a loaded
        // machine can pause the thread there, and that pause IS waiting --
        // so each bound below is the wanted wait plus exactly that interval.
        func gap(waited: Double?) throws -> (q: PlaybackQuality, slack: Double, firstSlack: Double) {
            let h = try Harness()
            let m = h.mouth
            let t = h.q.sync { m.enqueue(requestId: "g", text: "x") }
            try h.q.sync { try m.add(format: Self.tone(0.01).format, to: t) }
            let firstSlack: Double = h.q.sync {
                let t0 = HostClock.now
                m.add(buffer: Self.tone(0.2), to: t, renderedAt: t0)
                return HostClock.seconds(from: t0, to: HostClock.now)
            }
            h.render(seconds: 0.5)                           // the player runs past the first buffer
            let slack: Double = h.q.sync {
                let t0 = HostClock.now
                m.add(buffer: Self.tone(0.2), to: t, renderedAt: waited.map { HostClock.add(seconds: -$0, to: t0) })
                let s = HostClock.seconds(from: t0, to: HostClock.now)
                m.finishRender(t)
                return s
            }
            return (try #require(finished(m, h, seconds: 0.6)["g"]), slack, firstSlack)
        }
        let frame = 1000 / Self.tone(0.01).format.sampleRate // ms: the split is counted in player frames
        let tick = HostClock.seconds(from: 0, to: 1) * 1000  // ms: the host clock's own resolution
        let (queued, s1, f1) = try gap(waited: 0.1)          // rendered 100 ms before it was scheduled
        #expect(queued.gaps == 1 && queued.gapMs > 100)
        #expect(queued.gapQueuedMs >= 100 - frame && queued.gapQueuedMs <= 100 + s1 * 1000 + frame, "\(queued) slack \(s1)")
        #expect(abs(queued.gapRenderMs - (queued.gapMs - queued.gapQueuedMs)) < 1e-9)
        #expect(queued.queueWaitMaxMs >= 100 - tick && queued.queueWaitMaxMs <= max(100 + s1 * 1000, f1 * 1000) + tick)
        let (waitedOut, _, _) = try gap(waited: 5)           // waited longer than the whole gap
        #expect(waitedOut.gapQueuedMs == waitedOut.gapMs && waitedOut.gapRenderMs == 0 && waitedOut.queueWaitMaxMs >= 5_000 - tick)
        let (late, s3, _) = try gap(waited: 0)               // scheduled the moment it was rendered
        #expect(late.gapQueuedMs <= s3 * 1000 + frame && late.gapRenderMs >= late.gapMs - s3 * 1000 - frame, "\(late) slack \(s3)")
        let (unmeasured, _, _) = try gap(waited: nil)        // rendered ahead on purpose: no wait to speak of
        #expect(unmeasured.gaps == 1 && unmeasured.gapQueuedMs == 0 && unmeasured.gapRenderMs == unmeasured.gapMs)
    }

    /// Each gap is explained only by ITS buffer's wait: a long wait before one
    /// gap is never credited to another gap of the same line.
    @Test func aWaitExplainsOnlyItsOwnGap() throws {
        let h = try Harness()
        let m = h.mouth
        let t = h.q.sync { m.enqueue(requestId: "two", text: "x") }
        try h.q.sync { try m.add(format: Self.tone(0.01).format, to: t) }
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t) }
        h.render(seconds: 0.5)                                 // gap one: its buffer waited far longer than it
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t, renderedAt: HostClock.add(seconds: -5, to: HostClock.now)) }
        let first = h.q.sync { (gaps: t.gaps, ms: t.gapMs) }
        h.render(seconds: 0.5)                                 // gap two: its buffer did not wait at all
        let slack: Double = h.q.sync {
            let t0 = HostClock.now
            m.add(buffer: Self.tone(0.2), to: t, renderedAt: t0)
            let s = HostClock.seconds(from: t0, to: HostClock.now)
            m.finishRender(t)
            return s
        }
        let q = try #require(finished(m, h, seconds: 0.6)["two"])
        let frame = 1000 / Self.tone(0.01).format.sampleRate
        #expect(first.gaps == 1 && q.gaps == 2)
        #expect(abs(q.gapQueuedMs - first.ms) <= slack * 1000 + frame, "\(q) first \(first.ms)")   // gap one's, whole
        #expect(q.gapRenderMs >= q.gapMs - first.ms - slack * 1000 - frame && q.gapRenderMs > 0)       // gap two: the render's
    }

    /// What the daemon sends in speech_finished, under the names Python reads.
    @Test func playbackQualityEncodesTheSplitUnderItsWireNames() throws {
        let q = PlaybackQuality(gaps: 2, gapMs: 300, playedMs: 1_000, gapQueuedMs: 400, queueWaitMaxMs: 120)
        #expect(q.gapQueuedMs == 300 && q.gapRenderMs == 0)  // the queue never explains more than the gap
        let json = try JSONSerialization.jsonObject(with: JSONEncoder().encode(q)) as! [String: Any]
        #expect(Set(json.keys) == ["gaps", "gap_ms", "played_ms", "gap_queued_ms", "gap_render_ms", "queue_wait_max_ms"])
        #expect(try JSONDecoder().decode(PlaybackQuality.self, from: JSONEncoder().encode(q)) == q)
    }

    /// The next sentence of a reply, queued while the first still played and
    /// rendered too late, leaves a gap between them; a new reply after a
    /// natural silence does not.
    @Test func aQueuedSentenceThatStartsLateIsAGapButANewReplyIsNot() throws {
        let h = try Harness()
        let m = h.mouth
        let a = h.q.sync { m.enqueue(requestId: "a", text: "one") }
        try h.q.sync { try m.add(format: Self.tone(0.01).format, to: a) }
        h.q.sync { m.add(buffer: Self.tone(0.2), to: a); m.finishRender(a) }
        let b = h.q.sync { m.enqueue(requestId: "b", text: "two") }   // queued behind a
        h.render(seconds: 0.5)
        h.q.sync { m.add(buffer: Self.tone(0.2), to: b); m.finishRender(b) }
        let got = finished(m, h, seconds: 0.6)
        #expect(got["a"]?.gaps == 0 && (got["b"]?.gaps ?? 0) == 1)

        // A new reply after the last one played out: its silence is not owed.
        let h2 = try Harness()
        let m2 = h2.mouth
        let first = h2.q.sync { m2.enqueue(requestId: "first", text: "one") }
        try h2.q.sync { try m2.add(format: Self.tone(0.01).format, to: first) }
        h2.q.sync { m2.add(buffer: Self.tone(0.2), to: first); m2.finishRender(first) }
        h2.render(seconds: 0.5)
        h2.q.sync { m2.poll() }                                  // retired: nothing queued now
        let c = h2.q.sync { m2.enqueue(requestId: "c", text: "three") }
        h2.render(seconds: 0.3)
        h2.q.sync { m2.add(buffer: Self.tone(0.2), to: c); m2.finishRender(c) }
        #expect(finished(m2, h2, seconds: 0.5)["c"]?.gaps == 0)
    }

    /// One utterance whose second buffer arrives *lateBy* after the first
    /// played out; returns its playback quality.
    func utterance(_ m: Mouth, _ h: Harness, id: String, lateBy: Double) {
        let t = h.q.sync { m.enqueue(requestId: id, text: "x") }
        try? h.q.sync { try m.add(format: Self.tone(0.01).format, to: t) }
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t) }
        h.render(seconds: 0.2 + lateBy)
        h.q.sync { m.add(buffer: Self.tone(0.2), to: t); m.finishRender(t) }
    }

    /// The cushion is learned from measured gaps: a render as late as the
    /// recent ones lands before it is due once one has been seen; clean
    /// utterances let it go; it never exceeds its bound.
    @Test func thePlaybackCushionIsLearnedFromMeasuredGapsAndDecays() throws {
        let h = try Harness()
        let m = Mouth(surface: h.g.playback, queue: h.q, referenceTailSeconds: 0.5,
                      cushionUtterances: 2, cushionMaxSeconds: 1)
        let box = Finished()
        let task = Task { for await e in m.eventStream { if case .finished(let id, let q) = e { box.add(id, q) } } }
        func settle(_ s: Double) { h.render(seconds: s); h.q.sync { m.poll() } }
        utterance(m, h, id: "u1", lateBy: 0.25)          // no cushion yet: a gap
        settle(0.6)
        #expect(h.q.sync { m.cushionSeconds } > 0.2)
        utterance(m, h, id: "u2", lateBy: 0.15)          // as late, cushioned: no gap
        settle(1.2)
        utterance(m, h, id: "u3", lateBy: 0)              // clean
        settle(1.2)
        utterance(m, h, id: "u4", lateBy: 0)              // clean: the late one has left the window
        settle(1.2)
        Thread.sleep(forTimeInterval: 0.05)
        task.cancel()
        let got = box.all
        #expect((got["u1"]?.gaps ?? 0) == 1)
        #expect(got["u2"]?.gaps == 0, "\(got)")
        #expect(h.q.sync { m.cushionSeconds } == 0)

        let capped = Mouth(surface: h.g.playback, queue: h.q, referenceTailSeconds: 0.5,
                           cushionUtterances: 4, cushionMaxSeconds: 0.05)
        utterance(capped, h, id: "c1", lateBy: 0.3)
        h.render(seconds: 0.6); h.q.sync { capped.poll() }
        #expect(h.q.sync { capped.cushionSeconds } <= 0.05 + 1e-9)
    }

    @Test func staleQueuedSpeechIsDroppedNotSpoken() throws {
        let h = try Harness()
        let m = h.mouth
        h.q.sync { _ = m.enqueue(requestId: "old", text: "stale") }
        Thread.sleep(forTimeInterval: 0.05)
        var dropped: [String] = []
        let task = Task { for await e in m.eventStream { if case .dropped(let id, _) = e { dropped.append(id); break } } }
        h.q.sync { m.dropStale(maxAge: 0.01) }
        Thread.sleep(forTimeInterval: 0.05)
        task.cancel()
        #expect(h.q.sync { m.currentRequestId } == nil)
    }
}
}

extension OneAtATime {
@Suite(.serialized) struct EarsTests {
    /// A user who starts speaking 1.000 s into the run and talks for 1.2 s.
    static let onsetFrame: Int64 = 48_000
    static func burst(at frame: Int64 = onsetFrame) -> BurstVoice {
        BurstVoice(startFrame: frame, endFrame: frame + 57_600, amplitude: 0.1)
    }

    func collect(_ ears: Ears) -> (Task<Void, Never>, Box) {
        let box = Box()
        let t = Task { for await e in await ears.events { box.add(e) } }
        return (t, box)
    }

    final class Box: @unchecked Sendable {
        private let l = NSLock()
        private var items: [EarEvent] = []
        /// Soft pauses / resumes `driveActing` has already applied to the mouth.
        var acted = (pauses: 0, resumes: 0)
        func add(_ e: EarEvent) { l.lock(); items.append(e); l.unlock() }
        var all: [EarEvent] { l.lock(); defer { l.unlock() }; return items }
    }

    func drive(_ h: Harness, _ ears: Ears, seconds: Double) async {
        let steps = Int(seconds / 0.064)
        for _ in 0..<steps {
            h.render(seconds: 0.064)
            await ears.step()
        }
    }

    // MARK: the adaptive front end in the pipeline (AdaptiveFrontEnd.swift)

    /// A room tone (a fan, a TV under the bar) with bursts of speech over it.
    struct ToneRoom: RoomVoice {
        var amplitude: Float
        var bursts: [(start: Int64, end: Int64, amplitude: Float)] = []
        func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
            for i in 0..<count {
                let f = frame + Int64(i)
                var v = amplitude * Float(sin(2 * Double.pi * 220 * Double(f) / rate))
                for b in bursts where f >= b.start && f < b.end { v += b.amplitude * Float(sin(2 * Double.pi * 330 * Double(f) / rate)) }
                dst[i] = v
            }
        }
    }

    func frontEndRun(_ room: ToneRoom, seconds: Double, env: [String: String] = [:]) async throws -> (Box, Ears) {
        let h = try Harness(voice: room)
        var e = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"]
        e.merge(env) { $1 }
        let ears = Ears(config: AudioDaemonConfig.load(environment: e), vad: EnergyVAD(), turn: FixedTurn(probability: 0.1),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring,
                        echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: seconds)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        return (box, ears)
    }

    func turnEnds(_ b: Box) -> [TurnEnd] { b.all.compactMap { if case .turnEnd(let t) = $0 { return t }; return nil } }

    // MARK: the voice sample, cut at its window (live fix #7c)

    func sampleRun(_ room: ToneRoom, seconds: Double, window: Double, turnP: Float = 0.1, ringSeconds: Double = 30,
                   rawLagSeconds: Double = 0, env: [String: String] = [:]) async throws -> Box {
        let h = try Harness(voice: room, ringSeconds: ringSeconds)
        if rawLagSeconds > 0 {
            h.q.sync { h.g.rawLagQuanta = Int((rawLagSeconds * h.g.rate / Double(h.g.quantum)).rounded(.up)) }
        }
        var e = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600",
                 "JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS": String(window)]
        e.merge(env) { $1 }
        let ears = Ears(config: AudioDaemonConfig.load(environment: e), vad: EnergyVAD(), turn: FixedTurn(probability: turnP),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring,
                        echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: seconds)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        return box
    }

    /// (event index, sample) for each voice sample, and the index of each
    /// turn's end and of each time the user gave up the floor.
    func samples(_ b: Box) -> [(at: Int, v: VoiceSample)] {
        b.all.enumerated().compactMap { if case .voiceSample(let v) = $1 { return ($0, v) }; return nil }
    }
    func indices(_ b: Box, _ match: (EarEvent) -> Bool) -> [Int] {
        b.all.enumerated().compactMap { match($1) ? $0 : nil }
    }
    func missing(_ b: Box) -> [VoiceSampleMissing] {
        b.all.compactMap { if case .voiceSampleMissing(let m) = $0 { return m }; return nil }
    }

    /// A long turn's sample is its first window from the onset, sent as soon
    /// as that is captured -- while the user is still speaking, long before
    /// the turn is decided -- and the turn's end does not send another.
    @Test func aLongTurnsVoiceSampleIsItsWindowSentWhileTheUserStillSpeaks() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 288_000, 0.1)])       // 1 s .. 6 s
        let box = try await sampleRun(room, seconds: 8, window: 1000)
        let got = samples(box)
        let ends = indices(box) { if case .turnEnd = $0 { return true }; return false }
        let released = indices(box) { if case .floor(held: false) = $0 { return true }; return false }
        #expect(got.count == 1 && ends.count == 1 && released.count == 1, "\(got.count) \(ends) \(released)")
        let (at, v) = try #require(got.first)
        #expect(abs(v.raw16k.count - 16_000) <= 16, "\(v.raw16k.count) samples")    // the window: 1 s at 16 kHz
        #expect(at < released[0] && at < ends[0])                                    // before they stopped speaking
    }

    /// A turn shorter than the window: its sample is the whole turn, at its end.
    @Test func aTurnShorterThanTheWindowIsSampledWholeAtItsEnd() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 76_800, 0.1)])        // 0.6 s
        let box = try await sampleRun(room, seconds: 4, window: 3000)
        let got = samples(box)
        let ends = indices(box) { if case .turnEnd = $0 { return true }; return false }
        let turn = try #require(turnEnds(box).first)
        #expect(got.count == 1 && ends.count == 1)
        let v = try #require(got.first?.v)
        #expect(abs(Double(v.raw16k.count) - turn.speechMs * 16) <= 32, "\(v.raw16k.count) vs \(turn.speechMs) ms")
        #expect(got[0].at < ends[0])
    }

    /// 2026-11-25: a turn longer than what the raw ring holds came to the
    /// backend with no voice sample (raw_overwritten). Cut at its window, it
    /// has one, however long the turn goes on.
    @Test func aTurnLongerThanTheRawRingStillHasItsVoiceSample() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 336_000, 0.1)])       // 6 s of speech
        let box = try await sampleRun(room, seconds: 9, window: 1000, ringSeconds: 4)
        #expect(missing(box).isEmpty, "\(missing(box).map(\.reason))")
        #expect(samples(box).count == 1 && turnEnds(box).count == 1)
    }

    /// A raw tap trailing by more than the rest of the turn: the window could
    /// not be read before the turn was decided. The turn's end reads it then
    /// -- the window, not the whole turn.
    @Test func aWindowTheRawTapDeliversOnlyAfterTheTurnIsStillTheWindow() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 144_000, 0.1)])       // 2 s of speech
        let box = try await sampleRun(room, seconds: 8, window: 1000, rawLagSeconds: 2.5)
        let got = samples(box)
        let turn = try #require(turnEnds(box).first)
        #expect(got.count == 1 && missing(box).isEmpty, "\(missing(box).map(\.reason))")
        let v = try #require(got.first?.v)
        #expect(turn.speechMs > 2_000 && abs(v.raw16k.count - 16_000) <= 16, "\(v.raw16k.count) of \(turn.speechMs) ms")
    }

    /// A resumed turn shorter than the window: sampled at its end, from the
    /// resumption -- not from the first part's start.
    @Test func aShortResumedTurnIsSampledFromTheResumption() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 96_000, 0.02), (115_200, 163_200, 0.2)])
        let box = try await sampleRun(room, seconds: 6, window: 5000, turnP: 0.9)
        let resumed = try #require(turnEnds(box).first { $0.continues != nil }, "no resumed turn")
        let v = try #require(samples(box).last { $0.v.utteranceId == resumed.utteranceId }?.v)
        // The first part (1 s) and the pause (0.4 s) are not in it.
        #expect(Double(v.raw16k.count) / 16 < resumed.speechMs - 1_000, "\(v.raw16k.count) of \(resumed.speechMs) ms")
    }

    /// A resumed turn's words go on from the first part's start, but its
    /// voice sample is the resumption's own audio (the first part's is what
    /// the ring overwrites first) -- here the louder second burst.
    @Test func aResumedTurnsSampleIsTheResumptionsOwn() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 96_000, 0.02), (115_200, 288_000, 0.2)])
        let box = try await sampleRun(room, seconds: 8, window: 600, turnP: 0.9)
        let resumed = try #require(turnEnds(box).first { $0.continues != nil }, "no resumed turn: \(turnEnds(box).map(\.reason))")
        let v = try #require(samples(box).last { $0.v.utteranceId == resumed.utteranceId }?.v)
        #expect((v.raw16k.map { abs($0) }.max() ?? 0) > 0.15)                         // the resumption, not the first part
    }

    /// 2026-11-28: a refused sample was 84% silence (0.37 s of voice in
    /// 2.3 s). The sample says where the speaker was speaking: a pause inside
    /// the turn and the silence that ended it are not voiced.
    @Test func aSampleSaysWhereTheSpeakerWasSpeaking() async throws {
        // 0.5 s, a 0.3 s pause, 0.5 s; then silence until the turn ends.
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 72_000, 0.1), (86_400, 110_400, 0.1)])
        let box = try await sampleRun(room, seconds: 5, window: 5000)
        let v = try #require(samples(box).first?.v)
        let spans = v.voicedSpans
        #expect(spans.count == 2, "\(spans)")
        guard spans.count == 2 else { return }
        let gapS = Double(spans[1][0] - spans[0][1]) / 16_000
        #expect(abs(gapS - 0.3) < 0.15, "pause \(gapS) s in \(spans)")
        for sp in spans { #expect(abs(Double(sp[1] - sp[0]) / 16_000 - 0.5) < 0.15, "\(sp)") }
        #expect(spans[0][0] >= 0 && spans[1][1] <= v.raw16k.count)
        #expect(Double(v.raw16k.count - spans[1][1]) / 16_000 > 0.3, "trailing silence not voiced: \(spans) of \(v.raw16k.count)")
    }

    /// A long turn's window, cut while the user still speaks: voiced from the
    /// traced onset to its end. The pre-roll before the onset is the
    /// recogniser's margin, not voice.
    @Test func aWindowCutWhileTheUserSpeaksIsVoicedFromItsOnsetToItsEnd() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 288_000, 0.1)])       // speech from 1 s
        let box = try await sampleRun(room, seconds: 8, window: 1000)
        let v = try #require(samples(box).first?.v)
        let sp = try #require(v.voicedSpans.first, "no voiced span")
        #expect(v.voicedSpans.count == 1 && abs(sp[1] - v.raw16k.count) <= 16, "\(v.voicedSpans) of \(v.raw16k.count)")
        // The sample began a pre-roll before the burst; the span begins at the burst.
        let turn = try #require(turnEnds(box).first)
        let preRollS = Double(sp[0]) / 16_000
        #expect(preRollS > 0 && preRollS <= 0.6 && sp[0] < v.raw16k.count, "onset at \(preRollS) s, \(turn.utteranceId)")
    }

    /// The gate judges a sample by its speech against the room: a window cut
    /// while the user still speaks says so as it stood then; a sample read at
    /// the turn's end says it as the turn does.
    @Test func aSampleSaysHowClearItsSpeechWas() async throws {
        let long = try await sampleRun(ToneRoom(amplitude: 0.001, bursts: [(48_000, 288_000, 0.1)]), seconds: 8, window: 1000)
        let early = try #require(samples(long).first?.v.acoustics, "no acoustics on the window")
        #expect((early.snrDb ?? 0) > 20, "\(early) dB")                            // a tone at 0.1 over 0.001
        // Its opening is the utterance's own (the pre-roll caught the onset whole).
        #expect(early.clippedOnset == false, "opening \(String(describing: early.boundarySnrDb)) dB")
        let short = try await sampleRun(ToneRoom(amplitude: 0.001, bursts: [(48_000, 76_800, 0.1)]), seconds: 4, window: 3000)
        let v = try #require(samples(short).first?.v)
        #expect(v.acoustics != nil && v.acoustics == turnEnds(short).first?.acoustics)
    }

    // MARK: the tap alignment, learned live (TapAlignment.swift)

    /// Speech-like room audio: broadband (every frame its own hashed value,
    /// so nothing periodic for a correlator to lock onto falsely), in bursts
    /// with a syllable envelope.
    struct SpeechNoiseRoom: RoomVoice {
        var bursts: [(start: Int64, end: Int64)]
        var amplitude: Float = 0.1
        func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
            for i in 0..<count {
                let f = frame + Int64(i)
                guard bursts.contains(where: { f >= $0.start && f < $0.end }) else { dst[i] = 0.0005 * hashed(f &+ 7_919); continue }
                let env = Float(0.55 + 0.45 * sin(2 * Double.pi * 4 * Double(f) / rate))
                dst[i] = amplitude * env * hashed(f)
            }
        }
        func hashed(_ f: Int64) -> Float {
            var z = UInt64(bitPattern: f) &+ 0x9E37_79B9_7F4A_7C15
            z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
            z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
            z ^= z >> 31
            return Float(Double(z >> 11) / Double(1 << 53)) * 2 - 1
        }
    }

    /// `turns` one-second turns two seconds apart, the processed tap delayed
    /// `delayMs` behind the raw (as VPIO's processing is); the alignment
    /// starts at `startMs` and is learned from the turns.
    func alignmentRun(delayMs: Double, turns: Int, startMs: Double = 0) async throws -> (Box, Ears, URL) {
        let bursts: [(start: Int64, end: Int64)] = (0..<turns).map { (k: Int) -> (start: Int64, end: Int64) in
            (start: Int64(48_000 + k * 96_000), end: Int64(96_000 + k * 96_000))
        }
        let h = try Harness(voice: SpeechNoiseRoom(bursts: bursts))
        h.q.sync { h.g.processedDelayFrames = Int((delayMs / 1000 * h.g.rate).rounded()) }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("tapalign-live-\(UUID().uuidString)")
        let env = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600", "JARVIS_AUDIOD_RUNTIME_DIR": dir.path]
        let ears = Ears(config: AudioDaemonConfig.load(environment: env), vad: EnergyVAD(), turn: FixedTurn(probability: 0.1),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring,
                        echo: MouthReference(mouth: h.mouth))
        await ears.configureTapAlignment(route: "test-route", ms: startMs, basis: .configured, priorSeconds: 0,
                                         quantumFrames: h.g.quantum)
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: Double(turns) * 2 + 1.5)
        // The estimates are off the actor, at utility priority (a turn arriving
        // while one is being made is passed over, as live): waited for.
        for _ in 0..<1_000 where await ears.tapAlignmentLearner?.basis != .learned {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        try await Task.sleep(nanoseconds: 100_000_000)
        task.cancel()
        return (box, ears, dir)
    }

    /// While JARVIS plays, the processed tap has his echo removed and the raw
    /// has it: no turn spoken over him teaches the alignment.
    @Test func aTurnSpokenOverJarvisTeachesNothing() async throws {
        // As `speechOverDanielIsMeasuredAsContaminatedWithItsCleanTail`, with a
        // tone for his voice: he plays from the start (the canceller converges
        // on it), the user speaks 3.5 s in, over him.
        let h = try Harness(voice: SpeechNoiseRoom(bursts: [(start: 168_000, end: 225_600)]))
        h.q.sync { h.g.processedDelayFrames = 984 }
        let env = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600", "JARVIS_AUDIOD_AEC_MIN_WINDOWS": "2",
                   "JARVIS_AUDIOD_RUNTIME_DIR": FileManager.default.temporaryDirectory.appendingPathComponent("ta-\(UUID())").path]
        let ears = Ears(config: AudioDaemonConfig.load(environment: env), vad: EnergyVAD(), turn: FixedTurn(probability: 0.1),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring,
                        echo: MouthReference(mouth: h.mouth))
        await ears.configureTapAlignment(route: "r", ms: 0, basis: .configured, priorSeconds: 0, quantumFrames: h.g.quantum)
        let (task, box) = collect(ears)
        _ = h.voiceTone(seconds: 6, id: "jarvis")
        await drive(h, ears, seconds: 7.5)
        try await Task.sleep(nanoseconds: 500_000_000)
        task.cancel()
        let overlapped = samples(box).filter { $0.v.contamination.overlapMs > 0 }
        #expect(!overlapped.isEmpty && reports(box).isEmpty,
                "\(samples(box).map { $0.v.contamination.overlapMs }) overlap ms, \(reports(box))")
    }

    func reports(_ b: Box) -> [TapAlignmentReport] {
        b.all.compactMap { if case .tapAlignment(let r) = $0 { return r }; return nil }
    }

    /// The MacBook microphone's measured -20.5 ms, from a 0 ms start: learned
    /// on the user's speech, agreed by the policy's turns, kept for the route.
    @Test func theTapAlignmentIsLearnedFromTheUsersOwnSpeech() async throws {
        let (box, ears, dir) = try await alignmentRun(delayMs: 20.5, turns: 8)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ms = await ears.tapAlignment * 1000
        #expect(abs(ms - -20.5) < 0.5, "learned \(ms) ms; reports \(reports(box))")
        let basis = await ears.tapAlignmentLearner?.basis
        let tolerance = await ears.tapAlignmentLearner?.toleranceMs
        #expect(basis == .learned && tolerance == 10)                          // one capture quantum: 480 frames at 48 kHz
        #expect(abs((reports(box).first?.residualMs ?? 0) - -20.5) < 0.5)       // the first turn's, against the 0 ms start
        #expect(reports(box).filter(\.moved).count == 1 && reports(box).allSatisfy { $0.route == "test-route" })
        try await Task.sleep(nanoseconds: 200_000_000)                                  // the store's write is off the actor
        let kept = try #require(TapAlignmentStore.alignment(dir, route: "test-route"))
        #expect(abs(kept - -20.5) < 0.5)
    }

    /// A Bluetooth route's 314 ms (an AirPods restart logged the raw tap that
    /// far off): found on the sample itself, whatever Core Audio reports.
    @Test func aLargeOffsetIsFoundOnTheSampleItself() async throws {
        let (box, ears, dir) = try await alignmentRun(delayMs: 314, turns: 8)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ms = await ears.tapAlignment * 1000
        #expect(abs(ms - -314) < 0.5, "learned \(ms) ms; reports \(reports(box))")
    }

    /// Already right: the turns find nothing left between the taps, and the
    /// configured value is confirmed as learned (and kept), unchanged.
    @Test func aRightAlignmentIsConfirmedUnchanged() async throws {
        let (box, ears, dir) = try await alignmentRun(delayMs: 20.5, turns: 8, startMs: -20.5)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ms = await ears.tapAlignment * 1000
        let basis = await ears.tapAlignmentLearner?.basis
        #expect(abs(ms - -20.5) < 0.01 && basis == .learned, "\(ms) \(String(describing: basis))")
        #expect(!reports(box).isEmpty && reports(box).allSatisfy { abs($0.residualMs ?? 99) < 0.5 }, "\(reports(box))")
    }

    /// The runs, clipped to the sample, as offsets at the model rate.
    @Test func voicedRunsBecomeTheSamplesOffsets() {
        // 48 kHz frames, 16 kHz samples: three frames a sample.
        let runs: [(start: Int64, end: Int64)] = [(900, 3_000), (3_600, 4_800), (6_000, 9_000)]
        #expect(Ears.spans(runs, from: 1_200, framesPerSample: 3, count: 1_600) == [[0, 600], [800, 1_200]])
        #expect(Ears.spans(runs, from: 0, framesPerSample: 3, count: 2_000) == [[300, 1_000], [1_200, 1_600], [2_000, 2_000]].filter { $0[1] > $0[0] })
        #expect(Ears.spans(runs, from: 9_000, framesPerSample: 3, count: 1_000).isEmpty)
        #expect(Ears.spans([(10, 10)], from: 0, framesPerSample: 1, count: 100).isEmpty)          // an empty run
    }

    /// A room the VAD scores just under the start bar raises the bar above
    /// it, learned on idle windows, and starts no turn.
    @Test func anIdleRoomRaisesTheStartBarAndStartsNoTurn() async throws {
        let (box, ears) = try await frontEndRun(ToneRoom(amplitude: 0.0115), seconds: 3)
        let st = await ears.frontEndState
        #expect(turnEnds(box).isEmpty)
        #expect((st.speechFloor ?? 0) > 0.3 && st.start > 0.5 && st.cont < st.start)
    }

    /// The user's own turn is never learned as the room.
    @Test func aTurnIsNotLearnedAsTheRoom() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 105_600, 0.1)])
        let (box, ears) = try await frontEndRun(room, seconds: 4)
        #expect(turnEnds(box).count == 1)
        #expect((await ears.frontEndState.speechFloor ?? 1) < 0.05)
    }

    /// A turn is measured against the floor learned before it: its SNR over
    /// its speech, and an opening that began before the speech -- unclipped.
    @Test func aTurnReportsItsSnrAgainstTheRoomAndAnUnclippedOnset() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 105_600, 0.1), (192_000, 249_600, 0.1)])
        let (box, _) = try await frontEndRun(room, seconds: 7)
        let ends = turnEnds(box)
        #expect(ends.count == 2)
        let a = try #require(ends.last?.acoustics)
        #expect((a.snrDb ?? 0) > 20 && a.clippedOnset == false)
        // Over its speech-active windows only: a 0.1 sine is -23 dBFS; the
        // turn's trailing silence, counted in, would pull it ~2 dB down.
        #expect(abs((a.speechRmsDb ?? 0) - 10 * log10(0.005)) < 1.0)
        #expect(a.startThreshold >= 0.5 && a.continueThreshold < a.startThreshold)
    }

    /// The room raised the start bar; inside a turn, a soft stretch (between
    /// the continue bar and the start bar) longer than the silence ceiling is
    /// still the turn -- the raised bar never chops a soft syllable.
    @Test func aRaisedStartBarNeverChopsASoftStretchInsideATurn() async throws {
        let room = ToneRoom(amplitude: 0.0115, bursts: [(144_000, 192_000, 0.1), (192_000, 235_200, 0.008),
                                                        (235_200, 264_000, 0.1)])
        let (box, ears) = try await frontEndRun(room, seconds: 7)
        let st = await ears.frontEndState
        #expect(st.start > 0.55 && st.cont < 0.5)                      // the soft stretch scores ~0.5: between them
        #expect(turnEnds(box).count == 1)
    }

    /// Right after a turn its tail is not the room: within the hangover the
    /// floor learns nothing; past it, the room is learned again.
    @Test func theRoomIsNotLearnedWithinTheHangoverAfterATurn() async throws {
        let room = ToneRoom(amplitude: 0.0115, bursts: [(48_000, 105_600, 0.1)])
        let h = try Harness(voice: room)
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600",
                                                       "JARVIS_AUDIOD_FLOOR_HANGOVER_MS": "1500"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        var ended = false
        for _ in 0..<80 where !ended {                                   // to the turn's end
            await drive(h, ears, seconds: 0.064)
            ended = !turnEnds(box).isEmpty
        }
        #expect(ended)
        let atEnd = await ears.frontEndState.speechFloor
        await drive(h, ears, seconds: 1.0)                               // inside the hangover
        let inHangover = await ears.frontEndState.speechFloor
        await drive(h, ears, seconds: 2.0)                               // past it
        let after = await ears.frontEndState.speechFloor
        task.cancel()
        #expect(inHangover == atEnd)
        #expect(after != atEnd)
    }

    /// JARVIS's own voice is never learned as the room.
    @Test func jarvissOwnVoiceIsNeverLearnedAsTheRoom() async throws {
        let h = try Harness(voice: ToneRoom(amplitude: 0.004))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, _) = collect(ears)
        await drive(h, ears, seconds: 1.5)                               // the quiet room, learned
        let before = await ears.frontEndState.speechFloor
        _ = h.voiceTone(seconds: 3.0, id: "d")
        await drive(h, ears, seconds: 2.0)                               // while he speaks
        let during = await ears.frontEndState.speechFloor
        task.cancel()
        #expect(before != nil && during == before)
    }

    /// Counts what the ears ask of the mouth's reference.
    final class CountingReference: EchoReferenceProvider, @unchecked Sendable {
        let inner: EchoReferenceProvider
        private let lock = NSLock()
        private var _references = 0, _audibleSince = 0
        var references: Int { lock.withLock { _references } }
        var audibleSince: Int { lock.withLock { _audibleSince } }
        init(_ inner: EchoReferenceProvider) { self.inner = inner }
        private func count(_ reference: Bool) { lock.withLock { if reference { _references += 1 } else { _audibleSince += 1 } } }
        func reference(hostStart: UInt64, frames: Int, rate: Double) async -> (samples: [Float], overlapMs: Double) {
            count(true)
            return await inner.reference(hostStart: hostStart, frames: frames, rate: rate)
        }
        func isAudible() async -> Bool { await inner.isAudible() }
        func audible(since hostStart: UInt64) async -> Bool {
            count(false)
            return await inner.audible(since: hostStart)
        }
    }

    /// The room is learned on every idle window, and that never rebuilds
    /// JARVIS's reference on the mouth's queue (where his playback is
    /// scheduled): it asks only whether he was audible, in O(1).
    @Test func idleSamplingNeverRebuildsJarvissReferenceOnTheMouthsQueue() async throws {
        let h = try Harness(voice: ToneRoom(amplitude: 0.004))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let echo = CountingReference(MouthReference(mouth: h.mouth))
        let vad = EnergyVAD()
        let ears = Ears(config: cfg, vad: vad, turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: echo)
        let (task, _) = collect(ears)
        await drive(h, ears, seconds: 2.0)
        task.cancel()
        // One ask per idle window (all but the first, which has no history to look back over).
        let windows = Int(2.0 * vad.geometry.sampleRate / Double(vad.geometry.windowSamples))
        #expect(echo.audibleSince >= windows - 2, "\(echo.audibleSince) idle asks of \(windows) windows")
        #expect(echo.references == 0, "\(echo.references) reference reads")
        #expect(await ears.frontEndState.speechFloor != nil)
    }

    /// Speech already under way at the first captured sample -- a turn split
    /// at its maximum length goes on mid-speech -- is a clipped onset.
    @Test func aTurnThatBeginsMidSpeechIsAClippedOnset() async throws {
        let room = ToneRoom(amplitude: 0.001, bursts: [(48_000, 105_600, 0.1), (192_000, 360_000, 0.1)])
        let h = try Harness(voice: room)
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600",
                                                       "JARVIS_AUDIOD_MAX_UTTERANCE_S": "1.5"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 3.5)                               // the first turn: the room's floor read
        let before = try #require(await ears.frontEndState.energyFloorDb)
        await drive(h, ears, seconds: 5.5)                               // the long one, split mid-speech
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        // A span that began mid-speech measured the speech (-23 dBFS against
        // the room's -63): never learned as the floor, which stays where the
        // room put it (a reading of the room itself moves it by a fraction of a dB).
        let after = try #require(await ears.frontEndState.energyFloorDb)
        #expect(abs(after - before) < 0.3)
        let ends = turnEnds(box)
        let afterSplit = try #require(ends.firstIndex { $0.reason == "max_length" }.map { ends.index(after: $0) })
        #expect(afterSplit < ends.count)
        #expect(ends[afterSplit].acoustics?.clippedOnset == true)
    }

    @Test func preRollCarriesTheOnsetToSTTAndTheVoiceprint() async throws {
        let h = try Harness(voice: Self.burst())
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let stt = CountingTranscriber()
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: stt,
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 4)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        let events = box.all
        let start = try #require(events.compactMap { if case .speechStart(let s) = $0 { return s }; return nil }.first)
        #expect(start.preRollMs >= 512)                          // Silero's geometry, above the 500 ms floor
        #expect(!start.duringPlayback)
        let delay = try #require(start.onsetDelayMs)
        #expect(delay > 0)
        #expect(delay <= 512 + 30)                               // within the window grid's worst case
        #expect(start.preRollMs >= delay)                        // and the pre-roll reaches back past the true onset
        let end = try #require(events.compactMap { if case .turnEnd(let t) = $0 { return t }; return nil }.first)
        #expect(end.reason == "max_silence")                     // the model said "incomplete" (p = 0.1)
        // STT received audio from BEFORE the true onset: the first syllable survived.
        let fed = await stt.finished.first ?? 0
        #expect(Double(fed) / 16_000 * 1000 >= 1200 + 0.9 * start.preRollMs - 300)
        let sample = try #require(events.compactMap { if case .voiceSample(let v) = $0 { return v }; return nil }.first)
        #expect(sample.contamination.basis == "no_reference")    // Daniel was silent
        #expect(sample.raw16k.count > 16_000)
        let snap = await ears.preRoll
        #expect(snap.observations == 1)
    }

    /// The room a turn learns is the SOUND before the speech -- not the digital
    /// silence before that sound. Ears hands the trace its silence bound
    /// (`noise_floor.digital_silence_dbfs`): without it the oldest quarter of
    /// the span is the near-silence, the reading is no room, and nothing is
    /// learned (2026-12-27: readings down to -379 dBFS dragged a floor to -150).
    @Test func theRoomIsLearnedFromTheSoundBeforeTheSpeechNotTheSilenceBeforeThat() async throws {
        let h = try Harness(voice: StagedRoom())
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 4)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        #expect(box.all.contains { if case .turnEnd = $0 { return true }; return false })
        let learned = try #require(await ears.frontEndState.energyFloorDb)
        #expect(abs(learned - StagedRoom.roomDb) < 4, "learned \(learned) dBFS, the room is \(StagedRoom.roomDb)")
    }

    /// The turn's events in order: the sample (or why it is missing) and the turn end.
    func turnEvents(_ b: Box) -> [String] {
        b.all.compactMap {
            switch $0 {
            case .voiceSample: return "sample"
            case .voiceSampleMissing(let m): return "missing:\(m.reason)"
            case .turnEnd: return "turn_end"
            default: return nil
            }
        }
    }

    func runTurn(lagQuanta: Int = 0, stallRawAt: Double? = nil, rawSilent: Bool = false,
                 rawStartsAt: Double? = nil, ringSeconds: Double = 30) async throws -> (Box, Ears) {
        let h = try Harness(voice: Self.burst(), ringSeconds: ringSeconds)
        h.q.sync { h.g.rawLagQuanta = lagQuanta; h.g.rawStalled = rawSilent || rawStartsAt != nil }
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        if let at = stallRawAt {
            await drive(h, ears, seconds: at)
            h.q.sync { h.g.rawStalled = true }
            await drive(h, ears, seconds: 4 - at)
        } else if let at = rawStartsAt {
            await drive(h, ears, seconds: at)
            h.q.sync { h.g.rawStalled = false }          // the raw tap starts now, mid-turn
            await drive(h, ears, seconds: 4 - at)
        } else {
            await drive(h, ears, seconds: 4)
        }
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        return (box, ears)
    }

    /// The operator's Mac: every enrollment sample arrived without audio. The
    /// raw tap (a second HAL client) had not delivered the turn's last instant
    /// when the processed tap ended the turn; the early read was "not yet
    /// written", reported as lost. A raw tap trailing by ten callbacks still
    /// yields the whole sample, ahead of its turn.
    /// The turn says where the speech stopped, on the audio's clock: the
    /// voiced part and the silence the decision waited through add up to the
    /// turn's span, and the moment the speech stopped is a host time (read
    /// into `ended_ago_ms` as the turn leaves). The backend inferred it from
    /// speech_ms against when it heard speech_started -- two origins, and
    /// most turns came out negative (2026-11-13).
    @Test func theTurnSaysWhereTheSpeechStoppedOnTheAudioClock() async throws {
        let (box, _) = try await runTurn()
        let end = try #require(box.all.compactMap { if case .turnEnd(let t) = $0 { return t }; return nil }.first)
        let voiced = try #require(end.voicedMs), wait = try #require(end.endpointWaitMs)
        #expect(abs(voiced + wait - end.speechMs) < 0.5)
        #expect(end.reason == "max_silence" && wait >= 600 - 40)   // JARVIS_AUDIOD_TURN_MAX_SILENCE_MS
        let stopped = try #require(end.speechEndedHost), decided = try #require(end.decidedHost)
        #expect(stopped <= decided)                                  // the speech stopped before the end was decided
        #expect(abs(HostClock.seconds(from: stopped, to: decided) * 1000 - wait) < 5)   // one timeline
    }

    @Test func aRawTapThatTrailsStillDeliversTheSampleBeforeTheTurn() async throws {
        let (box, _) = try await runTurn(lagQuanta: 10)
        #expect(turnEvents(box) == ["sample", "turn_end"])
        let sample = try #require(box.all.compactMap { if case .voiceSample(let v) = $0 { return v }; return nil }.first)
        #expect(sample.raw16k.count > 16_000)
        #expect(box.all.allSatisfy { if case .gap = $0 { return false }; return true })
    }

    /// A raw tap that stops mid-utterance: the turn is not held forever and
    /// not sent silently without audio -- it says why.
    @Test func aStalledRawTapSendsTheTurnSayingWhy() async throws {
        let (box, _) = try await runTurn(stallRawAt: 1.8)
        #expect(turnEvents(box) == ["missing:raw_tap_behind", "turn_end"])
        let m = try #require(box.all.compactMap { if case .voiceSampleMissing(let m) = $0 { return m }; return nil }.first)
        #expect((m.rawBehindMs ?? 0) > 0)
    }

    /// 2026-11-25 13:15: a turn already under way when the raw tap started
    /// was reported twice -- "capture gap" and "no voice sample: raw_lost".
    /// It is one fact, said as what it is, and counted.
    @Test func aTurnBegunBeforeTheRawTapStartedSaysSoAndIsNoCaptureGap() async throws {
        let (box, ears) = try await runTurn(rawStartsAt: 1.5)
        #expect(turnEvents(box) == ["missing:raw_before_tap_start", "turn_end"])
        #expect(box.all.allSatisfy { if case .gap = $0 { return false }; return true })
        let m = try #require(box.all.compactMap { if case .voiceSampleMissing(let m) = $0 { return m }; return nil }.first)
        #expect(m.lostFrames > 0 && m.readLagMs == nil)
        #expect(await ears.tapProgress.sampleDrops == ["raw_before_tap_start": 1])
    }

    /// A raw ring too short for the turn and the wait after it: the span was
    /// overwritten before it was read -- said with how late the read came
    /// and how much the ring holds, the two that decide it.
    @Test func aSpanOverwrittenBeforeItWasReadSaysHowLateAndHowLong() async throws {
        let (box, ears) = try await runTurn(ringSeconds: 1.8)
        let m = try #require(box.all.compactMap { if case .voiceSampleMissing(let m) = $0 { return m }; return nil }.first)
        #expect(m.reason == "raw_overwritten")
        #expect(abs((m.ringSeconds ?? 0) - 1.8) < 0.01 && (m.readLagMs ?? -1) >= 0)
        #expect(box.all.allSatisfy { if case .gap = $0 { return false }; return true })
        #expect(await ears.tapProgress.sampleDrops["raw_overwritten"] == 1)
    }

    @Test func aRawTapThatNeverDeliveredIsNamed() async throws {
        let (box, ears) = try await runTurn(rawSilent: true)
        #expect(turnEvents(box) == ["missing:raw_tap_silent", "turn_end"])
        let progress = await ears.tapProgress
        #expect(progress.raw.frames == 0 && progress.processed.frames > 0 && !progress.pendingTurn)
    }

    @Test func tapProgressReportsBothTapsInStep() async throws {
        let (_, ears) = try await runTurn()
        let p = await ears.tapProgress
        #expect(p.raw.frames == p.processed.frames)
        #expect(p.raw.largestDeliveryMs > 0 && p.processed.largestDeliveryMs > 0)
        #expect(abs(p.rawTrailsMs ?? 99) < 1)
    }

    // MARK: - the differential timestamp watchdog

    func stalls(_ b: Box) -> [RawTapStall] {
        b.all.compactMap { if case .rawTapStalled(let s) = $0 { return s }; return nil }
    }

    /// Two bursts: one before the raw tap is restarted, one after.
    struct TwoBursts: RoomVoice {
        let a: BurstVoice, b: BurstVoice
        func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
            let src = frame < a.endFrame + 4_800 ? a : b
            src.fill(dst, frame: frame, count: count, rate: rate)
        }
    }

    /// A raw tap in step with the processed tap is never reported.
    @Test func aRawTapInStepIsNeverReportedStalled() async throws {
        let (box, _) = try await runTurn(lagQuanta: 10)
        #expect(stalls(box).isEmpty)
    }

    /// The operator's Mac, 2026-11-09: the raw tap stopped delivering while
    /// its engine still reported running, and every turn after went without
    /// its voice sample for an hour and a half. The watchdog sees the two taps
    /// part in host time and says so ONCE, with the tolerance it exceeded.
    @Test func aRawTapThatStopsMidStreamIsReportedOnceByHostTime() async throws {
        let (box, _) = try await runTurn(stallRawAt: 1.8)
        let s = stalls(box)
        #expect(s.count == 1)
        let st = try #require(s.first)
        #expect((st.silentMs ?? 0) > st.allowanceMs && st.allowanceMs > 0 && st.processedFrames > st.rawFrames)
    }

    /// A raw tap that never delivers is judged against this device's measured
    /// client start-up (the processed tap's start-to-first-callback), not a
    /// constant; an unarmed ring is never judged.
    @Test func aRawTapThatNeverStartsIsJudgedByMeasuredStartUp() async throws {
        let h = try Harness(voice: SilentRoom())
        h.q.sync { h.g.rawStalled = true; h.g.processed.ring.arm(at: h.host); h.g.raw.ring.arm(at: h.host) }
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 1)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        let st = try #require(stalls(box).first)
        #expect(st.trailsMs == nil && st.rawFrames == 0)
        // unarmed: never judged
        let (box2, _) = try await runTurn(rawSilent: true)
        #expect(stalls(box2).isEmpty)
    }

    /// Warm restart: the new raw ring replaces the starved one, the next turn
    /// carries its voice sample again, and the processed tap never stopped.
    @Test func aWarmRestartRestoresTheVoiceSample() async throws {
        let first = BurstVoice(startFrame: Self.onsetFrame, endFrame: Self.onsetFrame + 57_600, amplitude: 0.1)
        let second = BurstVoice(startFrame: Self.onsetFrame + 124_800, endFrame: Self.onsetFrame + 182_400, amplitude: 0.1)
        let h = try Harness(voice: TwoBursts(a: first, b: second))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 1.2)
        h.q.sync { h.g.rawStalled = true }
        await drive(h, ears, seconds: 1.8)
        #expect(stalls(box).count == 1)
        let ring = h.q.sync { h.g.restartRaw().ring }
        await ears.replaceRaw(ring)
        await drive(h, ears, seconds: 3.5)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        let events = turnEvents(box)
        // The turn the stall caught has no audio -- behind, or begun before
        // the new client's first frame if it ended after the restart -- and
        // says which.
        #expect(["missing:raw_tap_behind", "missing:raw_before_tap_start", "missing:raw_overwritten"]
                    .contains(events.first ?? ""), "\(events)")
        #expect(box.all.allSatisfy { if case .gap = $0 { return false }; return true })   // not a capture gap
        #expect(Array(events.suffix(2)) == ["sample", "turn_end"])
        #expect(stalls(box).count == 1)              // recovered: not reported again
    }

    @MainActor
    @Test func speechOverDanielIsMeasuredAsContaminatedWithItsCleanTail() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        // The user speaks 3.5 s in: after the canceller has been measured as
        // converged (the offline room's processed tap holds no Daniel at all).
        let h = try Harness(voice: Self.burst(at: 168_000))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600",
                                                       "JARVIS_AUDIOD_AEC_MIN_WINDOWS": "2"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, "I have three meetings on your calendar tomorrow, the first at nine with the design team, then lunch with finance at noon, and a call at four.", id: "d")
        await drive(h, ears, seconds: 3.4)
        let mid = await ears.aecStatus
        #expect(mid.armed && mid.mode == "converged" && (mid.residual ?? 1) <= cfg.aecReadyResidual && mid.windows >= 2)
        // Daniel stops shortly after the user starts (the barge-in), so the
        // utterance has a clean tail after his echo.
        await drive(h, ears, seconds: 1.0)                       // past the onset (≤ one window grid)
        _ = h.q.sync { h.mouth.stop(reason: "barge_in", requestedAt: HostClock.now) }
        await drive(h, ears, seconds: 2.5)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        let events = box.all
        let start = try #require(events.compactMap { if case .speechStart(let s) = $0 { return s }; return nil }.first)
        #expect(start.duringPlayback)
        let sample = try #require(events.compactMap { if case .voiceSample(let v) = $0 { return v }; return nil }.first)
        #expect(sample.contamination.basis == "measured")
        #expect(sample.contamination.coherentFraction > 0.05)
        #expect(sample.cleanFrom > 0 && sample.cleanFrom < sample.raw16k.count)
        // The clean part is after the stop (+ the echo path), and long.
        #expect(Double(sample.raw16k.count - sample.cleanFrom) / 16_000 > 0.5)
    }

    static let longReply = "I have three meetings on your calendar tomorrow, the first at nine with the design team, then lunch with finance at noon, a call at four with the board, and dinner at seven with the investors, after which you are free for the evening, sir."

    func harness(_ voice: RoomVoice, residualEcho: Float) throws -> Harness {
        let h = try Harness(voice: voice)
        h.q.sync { h.g.processedEchoGain = residualEcho }
        return h
    }

    func starts(_ b: Box) -> [SpeechStart] { b.all.compactMap { if case .speechStart(let s) = $0 { return s }; return nil } }
    func candidates(_ b: Box) -> [BargeCandidate] { b.all.compactMap { if case .candidate(let c) = $0 { return c }; return nil } }
    func decisions(_ b: Box) -> [DoubleTalkDecision] { b.all.compactMap { if case .doubleTalk(let d) = $0 { return d }; return nil } }

    /// Cold start (no calibration, nothing measured yet): an onset while Daniel
    /// plays is HELD — no utterance, Daniel not stopped — and offered to the
    /// speaker match; a confirmation opens its utterance from the held start.
    @MainActor
    @Test func coldStartOnsetsAreHeldForTheSpeakerMatch() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let h = try Harness(voice: Self.burst(at: 24_000))       // 0.5 s in: nothing measured yet
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, "Certainly sir, I will read the whole report to you now, every word of it.", id: "c")
        await drive(h, ears, seconds: 1.0)
        let s = await ears.aecStatus
        #expect(s.mode == "cold" && !s.armed && s.basis == "none" && s.suppressedOnsets >= 1 && s.unknownOnsets >= 1)
        #expect(starts(box).isEmpty)                                   // held: no utterance
        let c = try #require(candidates(box).first)
        #expect(c.decision.verdict == .unknown && c.decision.action == "verify" && !c.onsetAudio.isEmpty)
        // The decision says what the mouth was doing behind its reference:
        // mid-line, the line playing and part of it heard.
        let r = try #require(c.decision.reference)
        #expect(r.audibleNow && r.playing && r.tracks == 1 && r.playbackRate > 0 && (r.playedMs ?? 0) > 0)
        #expect(candidates(box).count == 1)                            // one per run, one at a time
        // The owner, confirmed: the utterance opens with the candidate's id,
        // from the held start (its pre-roll included).
        let opened = await ears.confirm(candidate: c.id)
        #expect(opened)
        await drive(h, ears, seconds: 0.3)
        task.cancel()
        let start = try #require(starts(box).first)
        #expect(start.utteranceId == c.id && start.duringPlayback && start.doubleTalk?.action == "verified")
        #expect(start.preRollMs >= Double(c.onsetAudio.count) / 16 - 1)
        #expect(await ears.confirm(candidate: c.id) == false)          // only once
    }

    /// Not confirmed: the held onset is dropped and learning resumes.
    @MainActor
    @Test func anUnconfirmedHeldOnsetIsReleased() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let h = try Harness(voice: Self.burst(at: 24_000))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, Self.longReply, id: "c")
        await drive(h, ears, seconds: 1.0)
        let c = try #require(candidates(box).first)
        await ears.release(candidate: c.id)
        #expect(await ears.confirm(candidate: c.id) == false)
        await drive(h, ears, seconds: 3.0)
        task.cancel()
        #expect(starts(box).isEmpty)
        #expect(await ears.aecStatus.windows >= 1)                     // measuring again
    }

    /// Without a speaker match to ask (check disabled), an undecided onset is
    /// held like an echo: never an utterance, never a stop.
    @MainActor
    @Test func undecidedWithoutASpeakerMatchIsHeld() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let h = try Harness(voice: Self.burst(at: 24_000))
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_BARGE_IN_SPEAKER_CHECK": "false"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, "Certainly sir, I will read the whole report to you now, every word of it.", id: "c")
        await drive(h, ears, seconds: 1.6)
        task.cancel()
        #expect(starts(box).isEmpty && candidates(box).isEmpty)
        #expect(decisions(box).first?.action == "hold")
        #expect(await ears.aecStatus.suppressedOnsets >= 1)
    }

    /// A canceller that leaves Daniel's residual on the processed tap (the
    /// real case): once the echo path is learned, his echo triggering the VAD
    /// is ignored, and the user talking over him is a barge-in.
    @MainActor
    @Test func residualEchoIsIgnoredAndTheUserOverItIsABargeIn() async throws {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let userAt: Int64 = 48_000 * 7                                  // 7 s in
        let h = try harness(Self.burst(at: userAt), residualEcho: 0.3)
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, Self.longReply, id: "d")
        await drive(h, ears, seconds: 6.8)
        let mid = await ears.aecStatus
        #expect(mid.mode == "doubletalk" && mid.armed && mid.basis == "learned", "\(mid)")
        #expect(mid.echoPath?.residualDb != nil && mid.echoPath?.rawResidualDb != nil && mid.echoPath?.gainDb != nil)
        // Daniel's echo set the VAD off, and after learning it was ignored.
        let echo = decisions(box).filter { $0.verdict == .echo }
        #expect(!echo.isEmpty && echo.allSatisfy { $0.action == "ignore" })
        #expect(mid.echoOnsets >= 1)
        #expect(starts(box).isEmpty, "\(starts(box).map { $0.doubleTalk as Any })")
        await drive(h, ears, seconds: 1.2)
        task.cancel()
        let start = try #require(starts(box).first, "\(decisions(box).suffix(4))")
        #expect(start.duringPlayback && start.doubleTalk?.verdict == .user && start.doubleTalk?.action == "stop")
    }

    /// The operator's Mac: a calibration seed whose coherence cannot separate
    /// (so only the energies decide), the echo path learned live — then the
    /// canceller leaks a residue Daniel's reference does not explain, on the
    /// processed tap only (the room is unchanged). The signal cannot tell
    /// that from a quiet user: the onset is held for the speaker match.
    /// Returns the ears, their events, the state before the leak and the
    /// candidate it raised.
    @MainActor
    func undecidedAfterLearning() async throws -> (Harness, Ears, Task<Void, Never>, Box, AECStatus, BargeCandidate) {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        let h = try harness(SilentRoom(), residualEcho: 0.3)
        let cfg = AudioDaemonConfig.load(environment: [
            "HOME": "/tmp", "JARVIS_AUDIOD_AEC_SEED_MEAN": "0.2", "JARVIS_AUDIOD_AEC_SEED_DEVIATION": "0.15",
            "JARVIS_AUDIOD_AEC_SEED_WINDOWS": "8", "JARVIS_AUDIOD_AEC_SEED_WINDOW_MS": "1024",
            "JARVIS_AUDIOD_AEC_SEED_DEVICE": "Mic"])
        #expect(cfg.rejected.isEmpty)
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth),
                        inputDevice: "Mic")
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, Self.longReply + " " + Self.longReply, id: "d")
        await drive(h, ears, seconds: 6.8)
        let learned = await ears.aecStatus
        #expect(learned.mode == "inseparable" && learned.basis == "learned" && learned.withheldWindows == 0, "\(learned)")
        #expect(learned.echoPath?.residualAboveDb != nil && learned.echoPath?.rawResidualAboveDb != nil)
        let before = candidates(box).count
        h.q.sync { h.g.processedResidueGain = 0.3 }
        for _ in 0..<12 where candidates(box).count == before { await drive(h, ears, seconds: 0.25) }
        try #require(candidates(box).count > before, "\(decisions(box).suffix(3))")
        let c = candidates(box)[before]
        #expect(c.decision.verdict == .unknown && c.decision.action == "verify" && c.decision.showsAnotherSource,
                "\(c.decision)")
        return (h, ears, task, box, learned, c)
    }

    /// The speaker match could not tell (no voiceprint, model not loaded, an
    /// older backend): the windows of that onset are NOT learned as echo —
    /// they may have held the user. Learning them is how a missed talk-over
    /// raised the bar under the next one (2026-11-09).
    @MainActor
    @Test func anOnsetNobodyCouldDecideDoesNotTeachTheEchoPath() async throws {
        let (h, ears, task, box, learned, c) = try await undecidedAfterLearning()
        await drive(h, ears, seconds: 1.2)
        await ears.release(candidate: c.id)                            // "resume", speaker unknown
        await drive(h, ears, seconds: 3.0)
        task.cancel()
        let s = await ears.aecStatus
        #expect(s.withheldWindows >= 2, "\(s)")
        #expect(s.windows <= learned.windows + 1, "learned \(learned.windows) -> \(s.windows)")
        let rose = (s.echoPath?.residualAboveDb ?? .infinity) - (learned.echoPath?.residualAboveDb ?? -.infinity)
        #expect(rose < 1, "the bar rose \(rose) dB under a voice nobody identified")
        #expect(starts(box).isEmpty)
    }

    /// The speaker match heard it and it was clearly not the owner: that run
    /// is what the canceller leaves of Daniel (or a voice JARVIS does not
    /// answer to), so it teaches, and the same leak is then just echo.
    @MainActor
    @Test func anOnsetTheMatchClearedTeachesTheEchoPath() async throws {
        let (h, ears, task, box, learned, c) = try await undecidedAfterLearning()
        await ears.release(candidate: c.id, notOwner: true)
        // The backend answers every held onset (each run of the leak is one).
        var answered: Set<String> = [c.id]
        for _ in 0..<28 {
            await drive(h, ears, seconds: 0.25)
            for n in candidates(box) where !answered.contains(n.id) {
                answered.insert(n.id)
                await ears.release(candidate: n.id, notOwner: true)
            }
        }
        task.cancel()
        let s = await ears.aecStatus
        #expect(s.windows >= learned.windows + 4, "\(s)")
        #expect((s.echoPath?.residualAboveDb ?? -.infinity) > (learned.echoPath?.residualAboveDb ?? .infinity))
        #expect(decisions(box).last?.verdict == .echo, "\(decisions(box).suffix(3))")
        #expect(starts(box).isEmpty)                                   // never an utterance, never a stop
    }

    func softPauses(_ b: Box) -> [SoftPause] { b.all.compactMap { if case .softPause(let p) = $0 { return p }; return nil } }
    func softResumes(_ b: Box) -> [(id: String, reason: String)] {
        b.all.compactMap { if case .softResume(let id, let r) = $0 { return (id, r) }; return nil }
    }

    /// Drive the ears and do for them what the daemon does: pause Daniel on a
    /// soft pause, resume him on a soft resume.
    func driveActing(_ h: Harness, _ ears: Ears, _ box: Box, seconds: Double) async {
        for _ in 0..<Int(seconds / 0.064) {
            h.render(seconds: 0.064)
            await ears.step()
            // Let the events land (the daemon acts on them as they come; here
            // a collector task carries them to the box).
            for _ in 0..<40 where (await ears.pendingPauseEvents) > softPauses(box).count + softResumes(box).count {
                try? await Task.sleep(nanoseconds: 1_000_000)
            }
            if softPauses(box).count > box.acted.pauses { box.acted.pauses = softPauses(box).count; h.q.sync { h.mouth.pause() } }
            if softResumes(box).count > box.acted.resumes {
                box.acted.resumes = softResumes(box).count
                h.q.sync { if h.mouth.isPaused { h.mouth.resume() } }
            }
        }
    }

    /// The operator's Mac as measured: a calibration seed over a 2048 ms
    /// window whose coherence cannot separate, the echo path learned live —
    /// and a room voice (the tests start it 12 s in, once it is learned).
    static let userAt: Int64 = 48_000 * 12
    @MainActor
    func learnedWithAUser(_ voice: RoomVoice) async throws -> (Harness, Ears, Task<Void, Never>, Box) {
        let renderer = SpeechRenderer(name: "Daniel", language: "en-GB")
        try #require(renderer.hasVoice)
        // A canceller that takes Daniel ~30 dB down, as a real one does: the
        // user is then far above what is left of him on the processed tap.
        let h = try harness(voice, residualEcho: 0.03)
        let cfg = AudioDaemonConfig.load(environment: [
            "HOME": "/tmp", "JARVIS_AUDIOD_AEC_SEED_MEAN": "0.2", "JARVIS_AUDIOD_AEC_SEED_DEVIATION": "0.15",
            "JARVIS_AUDIOD_AEC_SEED_WINDOWS": "8", "JARVIS_AUDIOD_AEC_SEED_WINDOW_MS": "2048",
            "JARVIS_AUDIOD_AEC_SEED_DEVICE": "Mic", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.1), stt: CountingTranscriber(),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth),
                        inputDevice: "Mic")
        let (task, box) = collect(ears)
        _ = await h.speak(renderer, Self.longReply + " " + Self.longReply, id: "d")
        await driveActing(h, ears, box, seconds: 11.8)
        let learned = await ears.aecStatus
        #expect(learned.basis == "learned" && learned.windowMs == 2048 && learned.echoPath?.residualAboveDb != nil,
                "\(learned)")
        #expect(softPauses(box).isEmpty, "Daniel alone paused himself: \(softPauses(box))")
        #expect(starts(box).isEmpty)
        return (h, ears, task, box)
    }

    /// The user starts talking over Daniel. The first instants of a voice are
    /// averaged away in the measurement window; the edge is not: Daniel is
    /// PAUSED at once, and because speech goes on once his echo has died the
    /// onset is held — still paused — for the speaker match. The owner: it
    /// becomes the turn, from its first word.
    @MainActor
    @Test func anEdgePausesDanielAndSpeechThatGoesOnBecomesTheTurn() async throws {
        let (h, ears, task, box) = try await learnedWithAUser(
            BurstVoice(startFrame: Self.userAt, endFrame: Self.userAt + 48_000 * 2, amplitude: 0.1))
        await driveActing(h, ears, box, seconds: 2.4)                  // ~1.3 s past the user's first sample
        for _ in 0..<100 where candidates(box).isEmpty { try? await Task.sleep(nanoseconds: 10_000_000) }
        let pause = try #require(softPauses(box).first, "\(decisions(box).suffix(4))")
        #expect(pause.decision.action == "pause" && pause.decision.edge && pause.decision.verdict != .user)
        #expect(h.q.sync { h.mouth.isPaused })
        let c = try #require(candidates(box).last)
        #expect(c.id == pause.id && c.paused && c.decision.action == "paused" && !c.onsetAudio.isEmpty)
        #expect(starts(box).isEmpty && softResumes(box).isEmpty)        // held: paused, not stopped, no turn yet
        // How fast, on the audio timeline: the candidate holds the pre-roll,
        // the user's first instants (the edge), Daniel's echo dying away, and
        // the first window of speech without him.
        let span = Double(c.onsetAudio.count) / 16_000
        #expect(span < 1.5, "the candidate spans \(span) s")
        // The match heard the owner: the daemon stops Daniel and confirms.
        _ = h.q.sync { h.mouth.stop(reason: "barge_in", requestedAt: HostClock.now) }
        let opened = await ears.confirm(candidate: c.id)
        #expect(opened)
        await driveActing(h, ears, box, seconds: 0.3)
        task.cancel()
        let start = try #require(starts(box).first)
        #expect(start.utteranceId == c.id && start.doubleTalk?.action == "verified")
        #expect(softResumes(box).isEmpty)
    }

    /// The same, but the match heard someone who is clearly not the owner (a
    /// television): Daniel RESUMES from where he paused, no turn, and that
    /// run of speech does not pause him again.
    @MainActor
    @Test func aPauseForSomeoneElseResumes() async throws {
        let (h, ears, task, box) = try await learnedWithAUser(
            BurstVoice(startFrame: Self.userAt, endFrame: Self.userAt + 48_000 * 2, amplitude: 0.1))
        await driveActing(h, ears, box, seconds: 2.4)                  // ~1.3 s past the user's first sample
        for _ in 0..<100 where candidates(box).isEmpty { try? await Task.sleep(nanoseconds: 10_000_000) }
        let c = try #require(candidates(box).last)
        #expect(c.paused && h.q.sync { h.mouth.isPaused })
        await ears.release(candidate: c.id, notOwner: true)
        for _ in 0..<100 where softResumes(box).isEmpty { try? await Task.sleep(nanoseconds: 10_000_000) }
        await driveActing(h, ears, box, seconds: 1.0)
        task.cancel()
        #expect(softResumes(box).map { $0.reason } == ["not_owner"])
        #expect(softPauses(box).count == 1)                            // the same voice does not pause him again
        #expect(h.q.sync { !h.mouth.isPaused && h.mouth.isAudible })
        #expect(starts(box).isEmpty)
    }

    /// A click — louder than any echo instant, gone at once: Daniel pauses,
    /// nothing is heard once his echo has died, and he resumes within the
    /// micro-window. No candidate, no turn.
    @MainActor
    @Test func anEdgeWithNothingAfterItResumesByItself() async throws {
        let (h, ears, task, box) = try await learnedWithAUser(
            BurstVoice(startFrame: Self.userAt, endFrame: Self.userAt + 4_800, amplitude: 0.1))
        let before = candidates(box).count
        await driveActing(h, ears, box, seconds: 2.0)
        task.cancel()
        try #require(softPauses(box).count >= 1, "\(decisions(box).suffix(4))")
        #expect(softResumes(box).first?.reason == "silent_after_pause")
        #expect(softResumes(box).count == softPauses(box).count)
        #expect(candidates(box).count == before && starts(box).isEmpty)
        #expect(h.q.sync { !h.mouth.isPaused && h.mouth.isAudible })
    }

    /// Nobody answers a paused onset: it is released after the verdict bound,
    /// and Daniel resumes — he is never left paused.
    @MainActor
    @Test func aPausedOnsetNobodyAnswersResumes() async throws {
        let (h, ears, task, box) = try await learnedWithAUser(
            BurstVoice(startFrame: Self.userAt, endFrame: Self.userAt + 48_000 * 2, amplitude: 0.1))
        await driveActing(h, ears, box, seconds: 4.5)
        task.cancel()
        #expect(softResumes(box).contains { $0.reason == "no_verdict" }, "\(softResumes(box))")
        #expect(h.q.sync { !h.mouth.isPaused })
    }

    /// Barge-in disabled: a user onset is still heard (a turn), never a stop.
    @Test func decisionActionsFollowConfiguration() {
        let d = DoubleTalkDecision(verdict: .user, reason: "converged", fraction: 0, fill: 1, mean: 0, deviation: 0,
                                   userBelow: 0, basis: "learned")
        #expect(d.action.isEmpty)                                      // the ears set it, from config
        let enc = try? JSONSerialization.jsonObject(with: JSONEncoder().encode(d)) as? [String: Any]
        #expect(enc?["user_below"] != nil && enc?["verdict"] as? String == "user")
    }

    // MARK: the floor, by the words so far (TurnClause.swift)

    /// A recogniser that has heard *text* (every partial, and the final).
    actor SaidTranscriber: StreamingTranscriber {
        let text: String
        init(_ text: String) { self.text = text }
        func reset() async {}
        func append(_ s: [Float]) async throws -> String { text }
        func finish() async throws -> String { text }
    }

    static let lexicon = ClauseLexicon(
        schema: ClauseLexicon.schemaName,
        openers: [.init(opens: "not only", resolvedBy: ["but"], strength: .extend),
                  .init(opens: "even though", resolvedBy: [], strength: .extend)],
        danglingHeads: [.init(name: "conjunction", strength: .hold, words: ["and", "and then"]),
                        .init(name: "auxiliary", strength: .extend, words: ["can", "i can"])],
        leading: ["um", "jarvis"])

    /// One burst of speech the recogniser heard as *said*; Smart Turn says
    /// "complete" (p 0.9) at once. The turn's end, and the floor events.
    func endOf(_ said: String, lexicon: ClauseLexicon?, timing: TurnTiming? = nil) async throws -> (TurnEnd, [Bool]) {
        let h = try Harness(voice: Self.burst())
        let cfg = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600",
                                                       "JARVIS_AUDIOD_TURN_HELD_MAX_SILENCE_MS": "1500"])
        let ears = Ears(config: cfg, vad: EnergyVAD(), turn: FixedTurn(probability: 0.9), stt: SaidTranscriber(said),
                        processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth),
                        turnTiming: timing)
        if let lexicon { #expect(await ears.setClauseLexicon(lexicon)) }
        let (task, box) = collect(ears)
        await drive(h, ears, seconds: 5)
        try await Task.sleep(nanoseconds: 50_000_000)
        task.cancel()
        let end = try #require(box.all.compactMap { if case .turnEnd(let t) = $0 { return t }; return nil }.first)
        let floor = box.all.compactMap { if case .floor(let held) = $0 { return held }; return nil }
        return (end, floor)
    }

    @Test func aFinishedSentenceEndsOnTheModelAsBefore() async throws {
        let (end, floor) = try await endOf("open messages please", lexicon: Self.lexicon)
        #expect(end.reason == "model" && end.floor == nil)
        #expect(floor == [true, false])                          // the floor taken, then given back
    }

    @Test func aTurnEndingOnAConjunctionIsHeldPastTheModelToTheHeldCeiling() async throws {
        let (end, _) = try await endOf("jarvis can you open messages and", lexicon: Self.lexicon)
        #expect(end.reason == "held_max_silence" && end.floor == "dangling_head:conjunction:and")
        #expect((end.endpointWaitMs ?? 0) >= 1500 - 64)            // the held ceiling, not the 600 ms one
        let (plain, _) = try await endOf("jarvis can you open messages and", lexicon: nil)
        #expect(plain.reason == "model")                           // without a lexicon: on sound, as before
    }

    @Test func anOpenClauseSkipsTheEarlyEnd() async throws {
        let (open, _) = try await endOf("um even though it rained", lexicon: Self.lexicon)
        #expect(open.reason != "model" && open.floor == "open_clause:even though:even though")
        let (resolved, _) = try await endOf("not only the notes but the mail", lexicon: Self.lexicon)
        #expect(resolved.reason == "model" && resolved.floor == nil)
    }

    /// A speaker whose longest pause inside a turn is learned (0.3 s): past
    /// it, a word that only EXTENDS the turn ("yes I can") lets the model end
    /// it; one that HOLDS it ("and") does not.
    @Test func pastTheSpeakersLongestPauseAnExtendEndsAndAHoldWaits() async throws {
        var timing = TurnTiming(k: 1, minObservations: 2)
        for _ in 0..<4 { timing.observe(pause: 0.3) }
        #expect(timing.pauseBound != nil)
        let (extended, _) = try await endOf("yes i can", lexicon: Self.lexicon, timing: timing)
        #expect(extended.reason == "model_after_pause" && extended.floor == "dangling_head:auxiliary:i can")
        let (held, _) = try await endOf("open it and", lexicon: Self.lexicon, timing: timing)
        #expect(held.reason == "held_max_silence")
    }

    @Test func aLexiconOfAnotherSchemaChangesNothing() async throws {
        var other = Self.lexicon
        other.schema = "turn_lexicon.0"
        let h = try Harness(voice: Self.burst())
        let ears = Ears(config: AudioDaemonConfig.load(environment: ["HOME": "/tmp"]), vad: EnergyVAD(),
                        turn: FixedTurn(), stt: SaidTranscriber("and"), processed: h.g.processed.ring,
                        raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        #expect(await ears.setClauseLexicon(other) == false)
    }
}
}

/// What a microphone hands over before a turn, in three stretches: a tone far
/// below anything a room makes (the near-digital-silence a device emits while
/// it starts), then the room's own hum, then a voice.
struct StagedRoom: RoomVoice {
    static let roomFrom: Int64 = 33_600                  // 0.7 s at 48 kHz
    static let amplitude: (hush: Float, room: Float) = (3e-9, 2e-4)
    /// The room's level: a sine of amplitude a has mean square a^2 / 2.
    static let roomDb = 10 * log10(Double(amplitude.room * amplitude.room) / 2)
    /// The voice starts 1.000 s into the run and talks for 1.2 s (EarsTests.onsetFrame).
    let voice = BurstVoice(startFrame: 48_000, endFrame: 48_000 + 57_600, amplitude: 0.1)

    func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
        voice.fill(dst, frame: frame, count: count, rate: rate)
        for i in 0..<count {
            let f = frame + Int64(i)
            let level = f < Self.roomFrom ? Self.amplitude.hush : Self.amplitude.room
            dst[i] += level * Float(sin(2 * .pi * 220 * Double(f) / rate))
        }
    }
}
