//  The adaptive front end on its own: the asymmetric floor, the Schmitt pair
//  bounded by the policy, the near-field breakthrough, the quiet baseline that
//  is kept and the loud room that is not, and a turn's acoustics. No audio.

import Foundation
import Testing
@testable import JARVISAudio

extension OneAtATime {
@Suite struct AdaptiveFrontEndTests {
    let settings = FrontEndSettings(minStart: 0.5, maxStart: 0.85, margin: 0.2, hysteresisGap: 0.15,
                                    releaseMin: 0.3, floorRise: 0.02, floorFall: 0.3, hangoverMs: 1500,
                                    breakthroughDb: 20, boundaryMs: 30, clipSnrDb: 12, noiseFloor: NoiseFloorBoundsTests.bounds)

    @Test func theFloorFallsFastAndRisesSlow() {
        var f = AsymmetricFloor()
        f.observe(0.1, rise: 0.02, fall: 0.3)
        #expect(f.value == 0.1)                                         // the first observation sets it
        f.observe(0.9, rise: 0.02, fall: 0.3)
        #expect(abs(f.value! - (0.1 + 0.8 * 0.02)) < 1e-12)            // a loud burst moves it a little
        f.observe(0.0, rise: 0.02, fall: 0.3)
        #expect(abs(f.value! - 0.116 * 0.7) < 1e-12)                    // quiet brings it straight down
        f.observe(.nan, rise: 0.02, fall: 0.3)
        #expect(abs(f.value! - 0.116 * 0.7) < 1e-12)                    // nothing learned from nothing
    }

    @Test func theStartBarIsClampedByThePolicyAndNeverDeafens() {
        var fe = AdaptiveFrontEnd(settings: settings)
        #expect(fe.roomStart == 0.5)                                     // no floor yet: the minimum
        for _ in 0..<400 { _ = fe.observeIdle(probability: 0.99) }      // a room the VAD hears as speech
        #expect(fe.roomStart == 0.85)                                    // the ceiling, never 1.0
        for _ in 0..<60 { _ = fe.observeIdle(probability: 0.0) }        // and when it goes quiet
        #expect(fe.roomStart == 0.5)
    }

    @Test func aTurnContinuesUnderAStrictlyLowerBar() {
        var fe = AdaptiveFrontEnd(settings: settings)
        #expect(fe.continueThreshold == 0.35 && fe.continueThreshold < fe.roomStart)
        for _ in 0..<400 { _ = fe.observeIdle(probability: 0.5) }       // floor 0.5: start 0.7
        #expect(abs(fe.roomStart - 0.7) < 1e-3 && abs(fe.continueThreshold - 0.55) < 1e-3)
        let tight = FrontEndSettings(minStart: 0.5, maxStart: 0.85, margin: 0.2, hysteresisGap: 0.15,
                                     releaseMin: 0.45, floorRise: 0.02, floorFall: 0.3, hangoverMs: 0,
                                     breakthroughDb: 20, boundaryMs: 30, clipSnrDb: 12, noiseFloor: NoiseFloorBoundsTests.bounds)
        #expect(AdaptiveFrontEnd(settings: tight).continueThreshold == 0.45)   // the release floor holds
    }

    @Test func speechFarAboveTheRoomsEnergyStartsAtTheMinimumWhateverTheRoom() {
        var fe = AdaptiveFrontEnd(settings: settings)
        for _ in 0..<400 { _ = fe.observeIdle(probability: 0.6) }
        _ = fe.observeNoiseFloor(meanSquare: 1e-6)                       // -60 dBFS
        #expect(fe.startThreshold(windowDb: -50) == fe.roomStart && fe.roomStart > 0.5)   // 10 dB: the room's bar
        #expect(fe.startThreshold(windowDb: -35) == 0.5)                // 25 dB above: the user at the mic
        #expect(fe.startThreshold(windowDb: nil) == fe.roomStart)
    }

    @Test func onlyAQuietRoomIsKeptAsTheDevicesBaseline() {
        var fe = AdaptiveFrontEnd(settings: settings)
        #expect(fe.observeIdle(probability: 0.05) == true)               // quiet: kept
        #expect(fe.baseline.speechFloor == 0.05)
        for _ in 0..<400 { _ = fe.observeIdle(probability: 0.9) }
        #expect(fe.roomStart == 0.85)                                    // tonight's room: loud
        // The baseline followed the floor only while its start bar stayed at
        // the minimum -- never into the loud room.
        let kept = try! #require(fe.baseline.speechFloor)
        #expect(kept + settings.margin <= settings.minStart + 1e-9)
        let next = AdaptiveFrontEnd(settings: settings, baseline: fe.baseline)
        #expect(next.roomStart == 0.5)                                   // the next boot starts at the minimum
    }

    @Test func aTurnsAcousticsAreItsSpeechAgainstTheFloorBeforeIt() {
        let fe = AdaptiveFrontEnd(settings: settings)
        let quiet = [Float](repeating: 0.001, count: 480)                // -60 dBFS
        let loud = [Float](repeating: 0.1, count: 480)                   // -20 dBFS
        let a = fe.acoustics(speechWindowsDb: [-20, -20, .nan], opening: quiet[...], ambientDb: -60,
                             startThreshold: 0.5, continueThreshold: 0.35)
        #expect(abs(a.snrDb! - 40) < 1e-6 && abs(a.speechRmsDb! + 20) < 1e-6)
        #expect(abs(a.boundarySnrDb!) < 1e-6 && a.clippedOnset == false)
        let clipped = fe.acoustics(speechWindowsDb: [-20], opening: loud[...], ambientDb: -60,
                                   startThreshold: 0.5, continueThreshold: 0.35)
        #expect(clipped.clippedOnset == true && abs(clipped.boundarySnrDb! - 40) < 1e-6)
        let unknown = fe.acoustics(speechWindowsDb: [], opening: loud[...], ambientDb: nil,
                                   startThreshold: 0.5, continueThreshold: 0.35)
        #expect(unknown.snrDb == nil && unknown.clippedOnset == nil && unknown.speechRmsDb == nil)
    }

    @Test func theBaselinesAreKeptPerMicrophoneOwnerOnly() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("fe-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let mac = FrontEndBaselineStore.key(uid: "BuiltInMicrophoneDevice", transport: "built_in")
        let pods = FrontEndBaselineStore.key(uid: "AA-BB", transport: "bluetooth")
        #expect(FrontEndBaselineStore.save(.init(speechFloor: 0.05, energyFloorDb: -62), key: mac, directory: dir))
        #expect(FrontEndBaselineStore.save(.init(speechFloor: 0.1, energyFloorDb: -55), key: pods, directory: dir))
        let all = FrontEndBaselineStore.load(dir)
        #expect(all[mac]?.energyFloorDb == -62 && all[pods]?.speechFloor == 0.1)
        let mode = try FileManager.default.attributesOfItem(atPath: FrontEndBaselineStore.url(dir).path)[.posixPermissions] as? Int
        #expect(mode == 0o600)
        try Data("not json".utf8).write(to: FrontEndBaselineStore.url(dir))
        #expect(FrontEndBaselineStore.load(dir).isEmpty)                 // unreadable: start from nothing
    }

    @Test func contradictoryBoundsAreResolvedAndNamed() {
        let c = AudioDaemonConfig.load(environment: ["HOME": "/h", "JARVIS_AUDIOD_VAD_MIN_START": "0.6",
                                                     "JARVIS_AUDIOD_VAD_MAX_START": "0.55",
                                                     "JARVIS_AUDIOD_VAD_RELEASE_MIN": "0.7"])
        #expect(c.vadMaxStart == 0.6 && c.vadReleaseMin < c.vadMinStart)
        #expect(c.rejected.contains { $0.contains("VAD_MAX_START") } && c.rejected.contains { $0.contains("VAD_RELEASE_MIN") })
        let fe = AdaptiveFrontEnd(settings: c.frontEndSettings)
        #expect(fe.continueThreshold < fe.roomStart)
    }
}
}
