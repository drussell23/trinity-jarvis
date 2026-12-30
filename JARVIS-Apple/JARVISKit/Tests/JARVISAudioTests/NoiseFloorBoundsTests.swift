//  The room's energy floor is a ROOM's: bounded, never learned from digital
//  silence, and never moved far by one turn -- when observed and when a saved
//  baseline is read.
//
//  Live 2026-12-27: a turn's SNR was reported as 219 dB. The onset trace reads
//  the floor from the oldest part of its span; when that part lay before the
//  capture began it was zeros (floored at the smallest float: -379 dBFS), and
//  the tracker -- which falls fast -- was dragged to -240 dBFS, kept for that
//  microphone, and climbed back about 2 dB a turn for the rest of the run.
//  Every window was then "far above the room": the near-field start bar and
//  the barge-in decisions read a room that did not exist.

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct NoiseFloorBoundsTests {
    static let bounds = NoiseFloorBounds(minDbfs: -130, maxDbfs: -40, digitalSilenceDbfs: -140, maxStepDbPerTurn: 6)
    let settings = FrontEndSettings(minStart: 0.5, maxStart: 0.85, margin: 0.2, hysteresisGap: 0.15,
                                    releaseMin: 0.3, floorRise: 0.02, floorFall: 0.3, hangoverMs: 1500,
                                    breakthroughDb: 20, boundaryMs: 30, clipSnrDb: 12, noiseFloor: bounds)

    private func meanSquare(_ db: Double) -> Float { Float(pow(10, db / 10)) }

    // MARK: digital silence is not a room

    @Test func digitalSilenceNeverMovesTheFloor() {
        var fe = AdaptiveFrontEnd(settings: settings)
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-80))
        let room = fe.energyFloorDb.value!
        #expect(abs(room - -80) < 1e-3)
        #expect(fe.observeNoiseFloor(meanSquare: Float.leastNormalMagnitude) == false)   // -379 dBFS
        #expect(fe.observeNoiseFloor(meanSquare: meanSquare(-141)) == false)             // just under the line
        #expect(fe.observeNoiseFloor(meanSquare: 0) == false)
        #expect(fe.energyFloorDb.value == room)
    }

    @Test func digitalSilenceFirstLeavesTheFloorUnlearned() {
        var fe = AdaptiveFrontEnd(settings: settings)
        _ = fe.observeNoiseFloor(meanSquare: Float.leastNormalMagnitude)
        #expect(fe.energyFloorDb.value == nil && fe.baseline.energyFloorDb == nil)
        #expect(fe.startThreshold(windowDb: -30) == fe.roomStart)        // no floor: no near-field shortcut
    }

    @Test func theTraceReadsTheRoomFromFramesThatHoldSound() {
        let rate = 16_000.0
        var x = [Float](repeating: 0, count: 8_000)                      // half a second the capture never held
        for i in 0..<8_000 { x.append(Float(sin(Double(i) * 0.3)) * 1e-4) }   // the room: -83 dBFS
        for i in 0..<8_000 { x.append(Float(sin(Double(i) * 0.3)) * 0.1) }    // speech
        let r = OnsetTraceBack.trace(x, sampleRate: rate, snrDb: 6, silence: meanSquare(-140))!
        #expect(abs(10 * log10(Double(r.noiseFloor!)) - -83) < 1.5)      // the room, not the silence before it
        #expect(abs(r.onsetIndex - 16_000) <= 160)                       // ...and the onset is the speech, not the room
        // Sound under the line is silence too: a device's dither is not a room.
        var faint = [Float](repeating: 1e-8, count: 8_000)               // -160 dBFS
        faint.append(contentsOf: x.suffix(16_000))
        let f = OnsetTraceBack.trace(faint, sampleRate: rate, snrDb: 6, silence: meanSquare(-140))!
        #expect(abs(10 * log10(Double(f.noiseFloor!)) - -83) < 1.5)
    }

    @Test func speechOutOfSilenceHasAnOnsetAndNoRoom() {
        let rate = 16_000.0
        var x = [Float](repeating: 0, count: 8_000)
        for i in 0..<8_000 { x.append(Float(sin(Double(i) * 0.3)) * 0.1) }    // silence, then speech at once
        let r = OnsetTraceBack.trace(x, sampleRate: rate, snrDb: 6, silence: meanSquare(-140))!
        #expect(r.onsetIndex == 8_000 && r.noiseFloor == nil)           // where the sound begins; no room heard
        let midSpeech = Array(x.suffix(8_000))                           // no silence before it, and no rise
        #expect(OnsetTraceBack.trace(midSpeech, sampleRate: rate, snrDb: 6, silence: meanSquare(-140)) == nil)
        let nothing = [Float](repeating: 0, count: 16_000)
        #expect(OnsetTraceBack.trace(nothing, sampleRate: rate, snrDb: 6, silence: meanSquare(-140)) == nil)
    }

    // MARK: one turn moves it a little

    @Test func oneTurnMovesTheFloorAtMostTheStep() {
        var fe = AdaptiveFrontEnd(settings: settings)
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-70))
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-125))           // fall 0.3 of 55 dB = 16.5 dB, unbounded
        #expect(abs(fe.energyFloorDb.value! - -76) < 1e-3)               // 6 dB, no more
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-78))            // 0.3 of 2 dB: inside the step, as tracked
        #expect(abs(fe.energyFloorDb.value! - -76.6) < 1e-3)
    }

    @Test func aRiseIsBoundedTheSameWay() {
        let fast = FrontEndSettings(minStart: 0.5, maxStart: 0.85, margin: 0.2, hysteresisGap: 0.15,
                                    releaseMin: 0.3, floorRise: 1, floorFall: 1, hangoverMs: 0,
                                    breakthroughDb: 20, boundaryMs: 30, clipSnrDb: 12, noiseFloor: Self.bounds)
        var fe = AdaptiveFrontEnd(settings: fast)
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-100))
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-60))
        #expect(abs(fe.energyFloorDb.value! - -94) < 1e-3)
    }

    // MARK: the bounds

    /// A step never leaves the bounds, wherever it starts: a floor that stood
    /// outside them (a value from before the bounds existed) comes back to the
    /// nearest bound, not one step closer to it.
    @Test func aStepFromOutsideTheBoundsLandsOnTheBound() {
        #expect(Self.bounds.stepped(from: -150, to: -147) == -130)
        #expect(Self.bounds.stepped(from: -20, to: -22) == -40)
        #expect(Self.bounds.stepped(from: -42, to: -30) == -40)
    }

    @Test func anObservationOutsideTheBoundsIsReadAtTheBound() {
        var quiet = AdaptiveFrontEnd(settings: settings)
        _ = quiet.observeNoiseFloor(meanSquare: meanSquare(-136))        // sound, but below any room measured
        #expect(quiet.energyFloorDb.value == -130)
        var loud = AdaptiveFrontEnd(settings: settings)
        _ = loud.observeNoiseFloor(meanSquare: meanSquare(-12))
        #expect(loud.energyFloorDb.value == -40)
    }

    @Test func aSavedBaselineOutsideTheBoundsIsReadAtTheBound() {
        let fe = AdaptiveFrontEnd(settings: settings, baseline: .init(speechFloor: 0.01, energyFloorDb: -150.4))
        #expect(fe.energyFloorDb.value == -130 && fe.baseline.energyFloorDb == -130)
        #expect(fe.baseline.speechFloor == 0.01)                         // the other domain is untouched
        let loud = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: -3))
        #expect(loud.energyFloorDb.value == -40)
        let fine = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: -97.7))
        #expect(fine.energyFloorDb.value == -97.7)
        let broken = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: .nan))
        #expect(broken.energyFloorDb.value == nil)                       // no number: not learned
    }

    @Test func aSavedBaselineThatWasOutOfBoundsHealsOnTheFirstRealTurn() {
        // The bound is where it is held, not a measurement of this room: the first
        // turn that holds sound is the room, whole -- not 2% of the way there.
        var fe = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: -150.4))
        #expect(fe.observeNoiseFloor(meanSquare: Float.leastNormalMagnitude) == false)
        #expect(fe.energyFloorDb.value == -130)                          // silence heals nothing
        #expect(fe.observeNoiseFloor(meanSquare: meanSquare(-85)) == true)   // ...and it is kept for the next boot
        #expect(abs(fe.energyFloorDb.value! - -85) < 1e-3 && abs(fe.baseline.energyFloorDb! - -85) < 1e-3)
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-120))           // from then on: a step a turn
        #expect(abs(fe.energyFloorDb.value! - -91) < 1e-3)
    }

    @Test func aSavedBaselineInsideTheBoundsMovesAStepATurnFromTheStart() {
        var fe = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: -97.7))
        _ = fe.observeNoiseFloor(meanSquare: meanSquare(-125))
        #expect(abs(fe.energyFloorDb.value! - -103.7) < 1e-3)
    }

    @Test func theReportedSnrOfATurnIsBoundedByTheBounds() {
        var fe = AdaptiveFrontEnd(settings: settings, baseline: .init(energyFloorDb: -240))
        for _ in 0..<50 { _ = fe.observeNoiseFloor(meanSquare: Float.leastNormalMagnitude) }
        let a = fe.acoustics(speechWindowsDb: [-21], opening: [], ambientDb: fe.energyFloorDb.value,
                             startThreshold: 0.5, continueThreshold: 0.35)
        #expect(a.snrDb! <= -21 - Self.bounds.minDbfs)                   // 109 dB at the very most, never 219
    }

    // MARK: configuration

    @Test func theBoundsComeFromTheConfigurationUnderTheirOwnNames() {
        let c = AudioDaemonConfig.load(environment: [
            "HOME": "/h", "JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS": "-120", "JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS": "-45",
            "JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS": "-135", "JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB": "3"])
        #expect(c.frontEndSettings.noiseFloor == NoiseFloorBounds(minDbfs: -120, maxDbfs: -45, digitalSilenceDbfs: -135,
                                                                  maxStepDbPerTurn: 3))
        #expect(c.rejected.isEmpty)
    }

    @Test func contradictoryNoiseFloorBoundsAreSettledAndNamed() {
        let c = AudioDaemonConfig.load(environment: [
            "HOME": "/h", "JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS": "-50", "JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS": "-60",
            "JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS": "-20", "JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB": "0"])
        let b = c.frontEndSettings.noiseFloor
        #expect(b.maxDbfs == b.minDbfs && b.digitalSilenceDbfs <= b.minDbfs && b.maxStepDbPerTurn > 0)
        #expect(c.rejected.contains { $0.contains("NOISE_FLOOR_MAX_DBFS") })
        #expect(c.rejected.contains { $0.contains("NOISE_FLOOR_DIGITAL_SILENCE_DBFS") })
        #expect(c.rejected.contains { $0.contains("NOISE_FLOOR_MAX_STEP_DB") })
    }
}
}
