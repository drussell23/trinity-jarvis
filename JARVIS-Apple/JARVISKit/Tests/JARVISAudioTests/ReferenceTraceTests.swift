//  ReferenceTraceTests.swift
//  The mouth's state behind an onset's reference (Mouth.referenceTrace), as
//  the double-talk decision reports it. 2026-11-30 09:08:04: an onset was
//  decided "no reference" while JARVIS was audibly speaking, and nothing said
//  why the reference was empty.

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite(.serialized) struct ReferenceTraceTests {
    @Test func anIdleMouthSaysItHasNothingToReadARateFrom() throws {
        let h = try Harness()
        let t = h.q.sync { h.mouth.referenceTrace(hostStart: h.host) }
        #expect(!t.audibleNow && t.tracks == 0 && t.retired == 0)
        #expect(t.playbackRate == 0)                        // the reference over any span is empty
        #expect(t.renderDone == nil && t.playedMs == nil && t.leftMs == nil)
        #expect(t.sinceAudibleMs == nil)                    // never audible
    }

    @Test func midLineItSaysHowFarInAndHowMuchIsLeft() throws {
        let h = try Harness()
        _ = h.voiceTone(seconds: 0.5, id: "a")
        h.render(seconds: 0.3)
        let t = h.q.sync { h.mouth.referenceTrace(hostStart: h.host) }
        #expect(t.audibleNow && t.playing && !t.paused)
        #expect(t.playbackRate == 22_050 && t.tracks == 1 && t.renderDone == true)
        let quantumMs = Double(h.g.quantum) / h.g.rate * 1000
        let played = try #require(t.playedMs), left = try #require(t.leftMs)
        #expect(played > 0 && left > 0)
        #expect(abs(played + left - 500) <= 2 * quantumMs + 1)  // the whole line, split where the listener is
        #expect(t.anchors > 0 && t.anchorPlaying == true)
        #expect(try #require(t.anchorLeadMs) >= 0)            // the span starts at or after its anchor
        #expect(t.sinceAudibleMs.map { $0 < 50 } ?? false)    // audible a moment ago
    }

    @Test func afterTheLineItSaysHowLongHeHasBeenSilent() throws {
        let h = try Harness()
        _ = h.voiceTone(seconds: 0.3, id: "a")
        h.render(seconds: 1.5)
        let t = h.q.sync { h.mouth.referenceTrace(hostStart: h.host) }
        #expect(!t.audibleNow && t.tracks == 0)
        #expect(t.sinceAudibleMs != nil)
    }

    @Test func aStoppedPlayerIsSaidToBeStopped() throws {
        let h = try Harness()
        _ = h.voiceTone(seconds: 1.0, id: "a")
        h.render(seconds: 0.3)
        _ = h.q.sync { h.mouth.stop(reason: "test", requestedAt: HostClock.now) }
        h.render(seconds: 0.2)
        let t = h.q.sync { h.mouth.referenceTrace(hostStart: h.host) }
        #expect(!t.playing && !t.audibleNow)
    }

    @Test func theDecisionCarriesItUnderTheWireNames() throws {
        var d = DoubleTalkDecision(verdict: .user, reason: "no_reference", fraction: nil, fill: 0, mean: nil,
                                   deviation: nil, userBelow: nil, basis: "learned")
        d.reference = ReferenceTrace(audibleNow: true, playing: true, paused: false, playbackRate: 22_050,
                                     tracks: 1, retired: 0, renderDone: false, playedMs: 950, leftMs: 0,
                                     sinceAudibleMs: 0, anchors: 12, anchorPlaying: false, anchorLeadMs: 31,
                                     outputLatencyMs: 9)
        let o = AudioDaemon.encode(d)
        let r = try #require(o["reference"] as? [String: Any])
        #expect(r["audible_now"] as? Bool == true && r["render_done"] as? Bool == false)
        #expect(r["played_ms"] as? Double == 950 && r["left_ms"] as? Double == 0)
        #expect(r["anchor_playing"] as? Bool == false && r["anchor_lead_ms"] as? Double == 31)
        #expect(r["playback_rate"] as? Double == 22_050 && r["since_audible_ms"] as? Double == 0)
        #expect(r["output_latency_ms"] as? Double == 9 && r["anchors"] as? Int == 12)
        d.reference = nil
        #expect(AudioDaemon.encode(d)["reference"] == nil)  // a provider that cannot tell says nothing
    }
}
}
