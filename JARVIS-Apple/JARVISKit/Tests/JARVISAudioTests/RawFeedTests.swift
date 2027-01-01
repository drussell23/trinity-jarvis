import Foundation
import Testing
@testable import JARVISAudio
import JARVISLink

extension OneAtATime {
struct RawFeedTests {
    // MARK: the delay and its faults

    static let policy = RawFeedPolicy(maxDriftMs: 120, transportMaxMs: 400, baselineReadings: 3, madFactor: 4, steadyMs: 10)
    func tracker(_ readings: [Double] = []) -> RawFeedTracker {
        var t = RawFeedTracker(policy: Self.policy, startMs: 0)
        for r in readings { _ = t.observe(r) }
        return t
    }

    @Test func aFeedStartsUnmeasuredAtItsConfiguredDelay() {
        let t = RawFeedTracker(policy: Self.policy, startMs: -7)
        #expect(t.lagMs == -7 && !t.measured && t.baselineMs == nil)
    }

    @Test func theStartIsTheMedianOfTheLatestSteadyReadings() {
        #expect(tracker([-20]).baselineMs == -20)
        #expect(tracker([-20, -22]).baselineMs == -21)
        #expect(tracker([-20, -24, -21]).baselineMs == -21)
        #expect(tracker([-20, -24, -21, -25]).baselineMs == -24)                 // the oldest has gone
        #expect(tracker([-20]).measured)
        #expect(RawFeedPolicy(maxDriftMs: 1, transportMaxMs: 1, baselineReadings: 0, madFactor: 1, steadyMs: 1).baselineReadings == 1)
    }

    /// The Mac's own steps: one is followed, two are a fault, and neither
    /// moves what the feed is compared with.
    @Test func a64MsStepIsFollowedAndASecondOneIsAFault() {
        var t = tracker([-20.5, -20.75, -20.5])
        #expect(t.observe(43.25) == nil && t.lagMs == 43.25 && t.baselineMs == -20.5)
        let f = t.observe(107.25)
        #expect(f == RawFeedFault(reason: .drifted, lagMs: 107.25, baselineMs: -20.5, limitMs: 120))
        #expect(t.lagMs == 107.25 && t.baselineMs == -20.5)                       // still followed until the restart
    }

    @Test func theDriftBoundIsPassedOnlyBeyondIt() {
        var t = tracker([0]); #expect(t.observe(120) == nil && t.observe(120.5)?.reason == .drifted)
        var back = tracker([0]); #expect(back.observe(-120.5)?.reason == .drifted)   // either way
    }

    @Test func aFeedPastItsTransportIsAFaultFromTheFirstReading() {
        var t = tracker()
        #expect(t.observe(3_051) == RawFeedFault(reason: .outOfBounds, lagMs: 3_051, baselineMs: nil, limitMs: 400))
        #expect(t.baselineMs == nil && t.lagMs == 3_051)
        #expect(t.observe(-400.5)?.reason == .outOfBounds)
        #expect(t.observe(400) == nil)
    }

    @Test func aReadingIsSteadyWithinTheMarginOrTheSpreadAlreadySeen() {
        var t = tracker([0]); _ = t.observe(10); #expect(t.baselineMs == 5)
        t = tracker([0]); _ = t.observe(10.5); #expect(t.baselineMs == 0)
        t = tracker([0]); _ = t.observe(-10.5); #expect(t.baselineMs == 0)                 // either way
        t = tracker([0, 8]); _ = t.observe(20)                                  // median 4, deviation 4: within 16
        #expect(t.baselineMs == 8)
        t = tracker([0, 8]); _ = t.observe(20.5); #expect(t.baselineMs == 4)
    }

    @Test func eachTransportHasItsOwnBoundAndAnUnknownOneTheOther() {
        var s = RawFeedSettings()
        s.transportMaxMs = ["built_in": 100, "bluetooth": 600, "other": 300]
        #expect(s.policy(transport: "built_in", maxDriftMs: 120).transportMaxMs == 100)
        #expect(s.policy(transport: "bluetooth", maxDriftMs: 120).transportMaxMs == 600)
        #expect(s.policy(transport: "thunderbolt", maxDriftMs: 120).transportMaxMs == 300)
        #expect(s.policy(transport: "built_in", maxDriftMs: 120).maxDriftMs == 120)
    }

    @Test func thePolicysNumbersAreReadAndABadOneIsRefused() {
        let c = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_RAW_FEED_STEADY_MS": "15",
            "JARVIS_AUDIOD_RAW_FEED_MAX_BUILT_IN_MS": "90", "JARVIS_AUDIOD_RAW_FEED_MIN_SNR_DB": "0",
            "JARVIS_AUDIOD_RAW_FEED_RESTART_MAX_PER_WINDOW": "2"])
        #expect(c.rawFeed.steadyMs == 15 && c.rawFeed.transportMaxMs["built_in"] == 90)
        #expect(c.rawFeed.restartMaxPerWindow == 2 && c.rawFeed.minSnrDb == RawFeedSettings().minSnrDb)
        #expect(c.rawFeed.transportMaxMs["usb"] == RawFeedSettings().transportMaxMs["usb"])
    }

    // MARK: restarts

    @Test func restartsWaitLongerEachTimeAndThenStop() {
        var b = RestartBreaker(maxPerWindow: 3, windowSeconds: 600, baseSeconds: 2, capSeconds: 3)
        #expect(b.ask(100) == .go)
        #expect(b.ask(101.5) == .wait(seconds: 0.5))
        #expect(b.ask(102) == .go)
        #expect(b.ask(104) == .wait(seconds: 1))                                 // 4 s, capped at 3
        #expect(b.ask(105) == .go)
        #expect(b.ask(200) == .degraded(seconds: 500))                          // until the first has left the window
        #expect(b.ask(699.5) == .degraded(seconds: 0.5))
        #expect(b.ask(700) == .go)
        #expect(b.ask(701) == .degraded(seconds: 1))
    }

    @Test func aStormOfFaultsNeverRestartsMoreThanAllowed() {
        var b = RestartBreaker(maxPerWindow: 3, windowSeconds: 600, baseSeconds: 2, capSeconds: 120)
        let made = (0..<5_990).filter { b.ask(Double($0) / 10) == .go }.count
        #expect(made == 3)
        #expect(RestartBreaker(maxPerWindow: 0, windowSeconds: 1, baseSeconds: 1, capSeconds: 1).maxPerWindow == 1)
    }

    // MARK: the search

    /// Words with uneven lengths and gaps, as speech has them; a regular
    /// rhythm would be alike in many places.
    static func words(_ seconds: Double, seed: UInt64, rate: Double = 16_000, room: Float = 0.0005) -> [Float] {
        var s = AlignSynth(seed), out: [Float] = []
        while Double(out.count) < seconds * rate {
            let long = Int((0.08 + 0.25 * s.uniform()) * rate), gap = Int((0.03 + 0.2 * s.uniform()) * rate)
            let loud = Float(0.03 + 0.2 * s.uniform())
            out += s.noise(long, level: loud) + s.noise(gap, level: room)
        }
        return Array(out.prefix(Int(seconds * rate)))
    }

    static func room(_ seconds: Double, seed: UInt64, rate: Double = 16_000) -> [Float] {
        var s = AlignSynth(seed); return s.noise(Int(seconds * rate), level: 0.0005)
    }

    func search(_ reference: [Float], _ signal: [Float], hopMs: Double = 10, corr: Double = 3.5, psr: Double = 20) -> RawFeedSearch.Found? {
        RawFeedSearch(reference: reference, signal: signal, signalRate: 16_000, modelRate: 16_000, hopMs: hopMs,
                      minCorrPsr: corr, minPsr: psr).run()
    }

    /// One sample is the finest step there is; less than that is no step.
    @Test func theStepIsAtLeastOneSample() {
        let said = Self.words(0.25, seed: 3)
        let signal = [Float](repeating: 0.001, count: 700) + said + [Float](repeating: 0.001, count: 900)
        #expect(search(said, signal, hopMs: 1.0 / 16)?.frame.rounded() == 700)
        #expect(search(said, signal, hopMs: 0) == nil)
    }

    @Test(arguments: [0, 7, 1_024, 48_821, 95_999])
    func theTurnIsFoundToTheSampleHoweverFarOff(_ at: Int) {
        let said = Self.words(2, seed: 3)
        let raw = Array(Self.room(6, seed: 4).prefix(at)) + said + Self.room(Double(96_000 - at) / 16_000 + 0.5, seed: 5)
        #expect(search(said, raw)?.frame == Double(at))
    }

    @Test func aTurnThatIsNotThereIsNotFound() {
        for seed in UInt64(1)...12 {
            let raw = Self.room(2, seed: seed) + Self.words(3, seed: seed + 100) + Self.room(2, seed: seed + 50)
            #expect(search(Self.words(1.5, seed: seed + 200), raw) == nil)
            #expect(search(Self.words(1.5, seed: seed + 200), Self.room(8, seed: seed)) == nil)
        }
    }

    /// The feed ends inside the turn's last hop.
    @Test func aTurnAtTheVeryEndOfTheFeedIsFound() {
        let said = Self.words(2.005, seed: 3)
        #expect(search(said, Self.room(1, seed: 4) + said.prefix(32_000))?.frame == 16_000)
    }

    @Test func theLoudnessBarIsAsked() {
        let said = Self.words(2, seed: 3), raw = Self.room(1, seed: 4) + said + Self.room(1, seed: 5)
        #expect(search(said, raw) != nil && search(said, raw, corr: 1_000) == nil)
    }

    @Test func aBarThatIsJustReachedIsPassed() throws {
        let said = Self.words(2, seed: 3), raw = Self.room(1, seed: 4) + Self.words(2, seed: 9).map { $0 * 0.2 } + said + Self.room(1, seed: 5)
        let noisy = zip(raw, Self.room(6, seed: 6)).map { $0 + $1 * 40 }
        let found = try #require(search(said, noisy))
        let place = try #require(EnvelopeSearch.find(EnvelopeSearch.levels(said, hop: 160), in: EnvelopeSearch.levels(noisy, hop: 160)))
        #expect(search(said, noisy, corr: place.psr, psr: found.psr) == found)
        #expect(search(said, noisy, corr: place.psr.nextUp) == nil && search(said, noisy, psr: found.psr.nextUp) == nil)
    }

    /// Someone louder goes on talking after the user has finished.
    @Test func theCutEndsWhereTheTurnDoes() {
        let said = Self.words(2, seed: 3)
        let raw = Self.room(1, seed: 4) + said + Self.words(12, seed: 8).map { $0 * 30 }
        #expect(search(said, raw)?.frame == 16_000)
    }

    @Test func nothingToSlideOrNothingSaidIsNoPlace() {
        #expect(EnvelopeSearch.find([1, 2, 3], in: [1, 2, 3]) == nil)
        #expect(EnvelopeSearch.find([1], in: [1, 2, 3]) == nil)
        #expect(EnvelopeSearch.find([5, 5, 5], in: [1, 2, 3, 4, 5]) == nil)
        #expect(EnvelopeSearch.find([1, 2, 3], in: [Float](repeating: 4, count: 50)) == nil)
        #expect(EnvelopeSearch.levels([1, 1], hop: 0).isEmpty && EnvelopeSearch.levels([1, 0], hop: 1) == [0, -160])
        #expect(EnvelopeSearch.levels([0, 0, 1, 1, 1], hop: 2) == [-160, 0])      // digital silence; the odd one left out
    }

    @Test func thePlaceIsWhereTheLevelsRiseAndFallAlike() {
        var signal = [Float](repeating: 0, count: 60); signal[10] = 9; signal[31] = 2; signal[33] = 4
        #expect(EnvelopeSearch.find([0, 1, 0, 2, 0], in: signal)?.offset == 30)   // the shape, not the loudest
        let r = EnvelopeSearch.likeness(EnvelopeSearch.unit([0, 1, 0, 2, 0])!, signal)!
        #expect(abs(r[30] - 1) < 1e-3 && r.allSatisfy { abs($0) <= 1.001 } && r[50] == 0)
    }

    @Test func alikeIsAskedOfEveryPlaceWhateverTheLoudness() {
        let shape: [Float] = [0, 1, 0, 2, 0], rest: [Float] = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3]
        #expect(EnvelopeSearch.find(shape, in: shape + rest)?.offset == 0)
        #expect(EnvelopeSearch.find(shape, in: rest + shape)?.offset == 10)
        let quiet = (shape + rest).map { $0 * 0.01 }
        let r = EnvelopeSearch.likeness(EnvelopeSearch.unit(shape.map { $0 * 0.01 })!, quiet)!
        #expect(r.count == 11 && abs(r[0] - 1) < 1e-3)
        #expect(EnvelopeSearch.unit([5, 5, 5]) == nil && EnvelopeSearch.unit([]) == nil)
        #expect(EnvelopeSearch.find(shape, in: [Float](repeating: 0, count: 3)) == nil)       // shorter than the shape
    }

    @Test func aSharpPeakIsMeasuredAgainstEverythingOutsideItsLobe() {
        func psr(_ v: [Float], _ top: Int) -> Double { EnvelopeSearch.sharpness(v, top: top) ?? -1 }
        #expect(abs(psr([1, 2, 1, 2, 5, 7, 10, 8, 6, 5, 1, 2, 1], 6) - 5.0257) < 1e-3)      // half its height is outside the lobe
        for (v, top) in [([10, 8, 1, 3, 2], 0), ([8, 10, 1, 3, 2], 1), ([1, 3, 2, 10, 8], 3), ([1, 3, 2, 8, 10], 4)] as [([Float], Int)] {
            #expect(abs(psr(v, top) - 9.798) < 1e-3, "\(v)")
        }
        #expect(prominence(of: 15, over: [10, 12]) == 4 && prominence(of: 5, over: [3, 3]) == .infinity)
        #expect(prominence(of: 5, over: [3]) == nil)                                          // nothing beside it to compare with
    }

    @Test func aTransformHoldsWhatItIsGiven() {
        #expect([1, 2, 3, 5, 8, 9].map(Spectrum.length) == [1, 2, 4, 8, 8, 16])
    }

    /// Off the actor, and cheap: ten seconds of raw feed.
    @Test func tenSecondsAreSearchedQuickly() {
        let a = EnvelopeSearch.levels(Self.words(2, seed: 1), hop: 160), b = EnvelopeSearch.levels(Self.words(10, seed: 2), hop: 160)
        var took: [Double] = []
        for _ in 0..<50 { let t = HostClock.now; _ = EnvelopeSearch.find(a, in: b); took.append(HostClock.seconds(from: t, to: HostClock.now) * 1000) }
        print("RAW_FEED_ENVELOPE_SEARCH_MS median \(took.sorted()[25]) max \(took.max()!)")
    }

    /// Near a delay already known, loudness only names the place: the exact
    /// search alone finds every turn that is there and none that is not.
    @Test func nearAKnownDelayTheExactSearchDecidesAlone() {
        for seed in UInt64(1)...12 { for seconds in [1.2, 3] {
            let said = Self.words(seconds, seed: seed), other = Self.words(seconds + 1.6, seed: seed + 200)
            let raw = Self.room(0.5, seed: 4) + said + Self.room(1.1, seed: 5)
            #expect(search(said, raw, corr: 0)?.frame == 8_000, "\(seed), \(seconds) s")
            #expect(search(said, other, corr: 0) == nil && search(said, Self.room(seconds + 1.6, seed: seed + 300), corr: 0) == nil)
        }}
    }

    // MARK: speech or the room

    @Test func aCutOfTheRoomIsNotSpeechAndAQuietVoiceIs() {
        let hop = 160
        let flat = SliceSpeech.measure(cut: EnvelopeSearch.levels(Self.room(2, seed: 2), hop: hop), voiced: [10..<190], minSnrDb: 10)
        #expect(flat.map { $0.snrDb < 3 && $0.fraction == 0 } == true, "\(String(describing: flat))")
        let said = SliceSpeech.measure(cut: EnvelopeSearch.levels(Self.words(2, seed: 3), hop: hop), voiced: [0..<200], minSnrDb: 10)
        #expect(said.map { $0.snrDb > 20 && $0.fraction > 0.4 } == true, "\(String(describing: said))")
    }

    @Test func theFloorIsTheQuietestTenthAndTheShareCountsFromTheBar() {
        let m = SliceSpeech.measure(cut: [-30, -50, -40, -20] + [Float](repeating: -50, count: 6), voiced: [0..<1, 2..<4, 12..<15], minSnrDb: 20)
        #expect(m == SliceSpeech(snrDb: 20, fraction: 2.0 / 3))                    // -30, -40 and -20, over -50
        #expect(SliceSpeech.measure(cut: [-30], voiced: [], minSnrDb: 20) == nil)
        #expect(SliceSpeech.measure(cut: [-30], voiced: [4..<9], minSnrDb: 20) == nil)
    }

    // MARK: how the audio reached us

    @Test func aDeliverysAgeAndItsLostFramesAreKept() {
        let ring = CaptureRing(seconds: 1, sampleRate: 1_000, maxCallbackFrames: 100)
        #expect(ring.deliveryClock.deliveries == 0)
        let ms = { (v: Double) in HostClock.ticks(ofSeconds: v / 1000) }, t0 = ms(50_000)
        ring.noteClock(frames: 10, sampleTime: 500, hostTime: t0, arrived: t0 + ms(64))
        #expect(ring.deliveryClock.missingFrames == 0)                             // where a device starts counting is not a loss
        ring.noteClock(frames: 10, sampleTime: 517, hostTime: t0, arrived: t0 + ms(20))
        ring.noteClock(frames: 20, sampleTime: 527, hostTime: t0, arrived: t0 + ms(30))
        var c = ring.deliveryClock
        #expect(c.deliveries == 3 && c.frames == 20 && c.missingFrames == 7 && c.queuedFrames == 30)
        #expect(abs(c.ageMs - 30) < 0.01 && abs(c.oldestMs - 64) < 0.01)
        ring.noteClock(frames: 20, sampleTime: .nan, hostTime: t0, arrived: t0)     // no sample time given: nothing said of loss
        ring.noteClock(frames: 20, sampleTime: 547, hostTime: t0, arrived: t0)
        c = ring.deliveryClock
        #expect(c.deliveries == 5 && c.missingFrames == 7 && c.ageMs == 0 && abs(c.oldestMs - 64) < 0.01)
        ring.noteClock(frames: 5, sampleTime: 0, hostTime: t0, arrived: t0)         // the device began again
        #expect(ring.deliveryClock.missingFrames == 7)
    }
}
}
