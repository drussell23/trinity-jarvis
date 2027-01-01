//  The "heard" cue: its shape as a signal, and that it goes through the
//  mouth like any utterance -- on the offline graph, nothing on a speaker.

@preconcurrency import AVFoundation
import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct CueToneTests {
    func mono(_ rate: Double = 22_050) -> AVAudioFormat { AVAudioFormat(standardFormatWithSampleRate: rate, channels: 1)! }

    func samples(_ b: AVAudioPCMBuffer, channel: Int = 0) -> [Float] {
        Array(UnsafeBufferPointer(start: b.floatChannelData![channel], count: Int(b.frameLength)))
    }

    @Test func itIsAsLongAsAskedAndStartsAndEndsAtSilence() throws {
        let b = try #require(CueTone.buffer(format: mono(), frequencyHz: 880, milliseconds: 50, levelDb: -26))
        #expect(Int(b.frameLength) == Int((22_050 * 0.050).rounded()))
        let s = samples(b)
        // A click is a jump from or to silence: the pulse begins and ends AT zero, and near it.
        #expect(s.first == 0 && abs(s.last!) < 1e-6)
        #expect(s.prefix(8).allSatisfy { abs($0) < 0.002 } && s.suffix(8).allSatisfy { abs($0) < 0.002 })
    }

    @Test func itsPeakIsTheLevelAskedForAndNoLouder() throws {
        for db in [-26.0, -40.0, -12.0] {
            let b = try #require(CueTone.buffer(format: mono(), frequencyHz: 880, milliseconds: 50, levelDb: db))
            let peak = samples(b).map(abs).max()!
            let asked = Float(pow(10, db / 20))
            #expect(peak <= asked * 1.0001 && peak >= asked * 0.9, "at \(db) dB the peak was \(peak) of \(asked)")
        }
        // A level above full scale is not a way to be louder than full scale.
        let loud = try #require(CueTone.buffer(format: mono(), frequencyHz: 880, milliseconds: 50, levelDb: 12))
        #expect(samples(loud).map(abs).max()! <= 1.0)
    }

    @Test func itIsAToneAtThePitchAskedFor() throws {
        let b = try #require(CueTone.buffer(format: mono(48_000), frequencyHz: 880, milliseconds: 100, levelDb: -20))
        let s = samples(b)
        let crossings = zip(s, s.dropFirst()).filter { ($0 < 0) != ($1 < 0) && $0 != 0 }.count
        // 880 Hz for a tenth of a second crosses zero about 176 times.
        #expect(abs(crossings - 176) <= 3, "crossed zero \(crossings) times")
    }

    @Test func everyChannelCarriesIt() throws {
        let stereo = AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 2)!
        let b = try #require(CueTone.buffer(format: stereo, frequencyHz: 880, milliseconds: 50, levelDb: -26))
        #expect(samples(b, channel: 0) == samples(b, channel: 1) && samples(b, channel: 1).map(abs).max()! > 0.01)
    }

    @Test func whatCannotBeBuiltIsNotBuilt() {
        #expect(CueTone.buffer(format: mono(), frequencyHz: 20_000, milliseconds: 50, levelDb: -26) == nil)   // above Nyquist
        #expect(CueTone.buffer(format: mono(), frequencyHz: 880, milliseconds: 0.01, levelDb: -26) == nil)    // under two frames
        #expect(CueTone.buffer(format: mono(), frequencyHz: 0, milliseconds: 50, levelDb: -26) == nil)
        let ints = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 22_050, channels: 1, interleaved: true)!
        #expect(CueTone.buffer(format: ints, frequencyHz: 880, milliseconds: 50, levelDb: -26) == nil)
    }

    /// The daemon plays it as it plays a line (AudioDaemon.playCue): enqueued,
    /// given its format and one buffer, finished. It starts, plays for its
    /// own length with no gap, and ends -- and the reference the echo
    /// canceller reads holds exactly what was played.
    @Test func itPlaysThroughTheMouthLikeAnyUtterance() async throws {
        final class Seen: @unchecked Sendable {
            private let lock = NSLock()
            private var events: [String] = []
            private var quality: PlaybackQuality?
            func note(_ e: String, _ q: PlaybackQuality? = nil) { lock.withLock { events.append(e); if let q { quality = q } } }
            var all: ([String], PlaybackQuality?) { lock.withLock { (events, quality) } }
        }
        let h = try Harness()
        let m = h.mouth
        let fmt = AVAudioFormat(standardFormatWithSampleRate: h.g.rate, channels: 1)!
        let pulse = try #require(CueTone.buffer(format: fmt, frequencyHz: 880, milliseconds: 50, levelDb: -26))
        let seen = Seen()
        let events = m.eventStream                            // taken before anything plays: nothing is missed
        let track: UtteranceTrack = try h.q.sync {
            let t = m.enqueue(requestId: "cue-1", text: "")
            try m.add(format: fmt, to: t)
            m.add(buffer: pulse, to: t)
            m.finishRender(t)
            return t
        }
        h.render(seconds: 0.5)
        h.q.sync { m.poll() }
        // The events are AWAITED here, as they arrive -- bounded by a
        // deadline. This blocked a cooperative-pool thread with Thread.sleep
        // while the task reading them needed one: under a full parallel run
        // the reader starved past the deadline and the test failed with the
        // mouth having done everything right.
        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                for await e in events {
                    switch e {
                    case .started(let id): seen.note("started \(id)")
                    case .finished(let id, let q): seen.note("finished \(id)", q)
                    case .dropped(let id, let why): seen.note("dropped \(id) \(why)")
                    case .stopped: seen.note("stopped")
                    }
                    if seen.all.0.count >= 2 { return }
                }
            }
            group.addTask { try? await Task.sleep(for: .seconds(5)) }   // the bound, not a cadence
            await group.next()
            group.cancelAll()
        }
        let (heard, quality) = seen.all
        #expect(heard == ["started cue-1", "finished cue-1"])
        let q = try #require(quality)
        #expect(q.gaps == 0 && abs(q.playedMs - 50) < 2, "played \(q.playedMs) ms with \(q.gaps) gaps")
        #expect(track.renderedFrames == Int(pulse.frameLength))
        #expect(h.q.sync { m.currentRequestId } == nil)       // nothing is left queued behind it
    }
}
}
