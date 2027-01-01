//  What the screen's changes are told as, and what is left out as noise.

import Foundation
import Testing
@testable import JARVISSight

nonisolated(unsafe) let given: [String: [String: Any]] = [
    "outbox": ["max_events": 4, "max_bytes": 2000],
    "hidden": ["max_age_ms": 1_000_000_000, "answer_ms": 200],
    "burst": ["quiet_frames": 3, "max_ms": 500, "max_waste": 0.25],
    "regions": ["match_overlap": 0.5, "max_regions": 4, "max_hashes": 8, "noise_levels": 2],
    "cycle": ["horizon_s": 5, "min_repeats": 2],
    "periodic": ["max_spread": 0.15, "max_off_beat": 0.2, "min_events": 4, "reset_after_s": 90, "report_hz": 0.1],
    "media": ["min_window_fraction": 0.1, "min_unseen_fraction": 0.7, "min_fps": 8, "exit_fps": 4, "sustain_s": 2,
              "report_hz": 0.5],
]
let eventSettings = try! EventSettings(given)
func ms(_ n: Double) -> UInt64 { UInt64(n * 1_000_000) + 1_000_000_000 }
func box(_ x: Double, _ y: Double, _ w: Double = 10, _ h: Double = 10) -> Box { Box(x: x, y: y, width: w, height: h) }

@Suite struct EventSettingsTests {
    @Test func everyNumberIsRead() {
        #expect(eventSettings.outbox == .init(maxEvents: 4, maxBytes: 2000))
        #expect(eventSettings.hidden == .init(maxAgeMs: 1_000_000_000, answerMs: 200))
        #expect(eventSettings.burst == .init(quietFrames: 3, maxMs: 500, maxWaste: 0.25))
        #expect(eventSettings.regions == .init(matchOverlap: 0.5, maxRegions: 4, maxHashes: 8, noiseLevels: 2))
        #expect(eventSettings.cycle == .init(horizonS: 5, minRepeats: 2))
        #expect(eventSettings.periodic == .init(maxSpread: 0.15, maxOffBeat: 0.2, minEvents: 4, resetAfterS: 90, reportHz: 0.1))
        #expect(eventSettings.media == .init(minWindowFraction: 0.1, minUnseenFraction: 0.7, minFps: 8, exitFps: 4,
                                        sustainS: 2, reportHz: 0.5))
    }

    @Test func oneThatIsMissingOrUnusableIsNamed() {
        for (part, values) in given {
            var without = given; without[part] = nil
            #expect(throws: FieldRefused(part)) { try EventSettings(without) }
            for key in values.keys {
                for wrong in [nil, "1", true, 0, -1, Double.infinity, Double.nan] as [Any?] {
                    var bad = given; bad[part]![key] = wrong
                    #expect(throws: FieldRefused("\(part).\(key)")) { try EventSettings(bad) }
                }
            }
        }
    }

    @Test func aFractionIsUnderOneACountIsWholeAndMediaIsLeftBelowWhereItBegan() {
        for (part, key, wrong) in [("burst", "max_waste", 1.0), ("burst", "quiet_frames", 1.5), ("media", "exit_fps", 8.1)] {
            var bad = given; bad[part]![key] = wrong
            #expect(throws: FieldRefused("\(part).\(key)")) { try EventSettings(bad) }
        }
        var same = given; same["media"]!["exit_fps"] = 8
        #expect(throws: Never.self) { try EventSettings(same) }
    }
}

@Suite struct BoxTests {
    @Test func boxesThatTouchNothingStayApartAndNearOnesAreOne() {
        #expect(Box.merged([box(0, 0), box(12, 0)], maxWaste: 0.25) == [box(0, 0, 22, 10)])         // 2 of 22 empty
        #expect(Box.merged([box(100, 0), box(0, 50), box(0, 0)], maxWaste: 0.25) == [box(0, 0), box(100, 0), box(0, 50)])
        #expect(Box.merged([box(0, 0), box(10, 0, 0, 10), box(0, 0, -5, 5)], maxWaste: 0.25) == [box(0, 0)])
        #expect(Box.merged([box(0, 0), box(20, 0)], maxWaste: 1.0 / 3) == [box(0, 0, 30, 10)])      // exactly at the limit
    }

    @Test func aUnionIsRightAwayFromTheCorner() {
        #expect(box(30, 40).union(box(45, 60, 5, 7)) == box(30, 40, 20, 27) && box(45, 60, 5, 7).union(box(30, 40)) == box(30, 40, 20, 27))
        #expect(box(0, 0).waste(box(5, 0)) == 0 && box(0, 0).waste(box(5, 5)) == 50.0 / 225 && box(0, 0, 0, 0).waste(box(0, 0, 0, 0)) == 0)
        #expect(box(0, 0, 0.25, 0.5).waste(box(0.75, 0, 0.25, 0.5)) == 0.5)
    }

    @Test func smallerThanAPointIsStillAPlace() {
        let tiny = box(0, 0, 0.5, 0.5)
        #expect(tiny.area == 0.25 && box(0, 0, 0, 9).area == 0 && box(0, 0, 9, -1).area == 0)
        #expect(tiny.overlap(tiny) == 1 && box(0, 0).contains(tiny) && Box.merged([tiny], maxWaste: 0.25) == [tiny])
        #expect(Box.merged([box(0, 0), box(9.5, 9.5)], maxWaste: 0.25) == [box(0, 0, 19.5, 19.5)])      // a quarter point shared
    }

    @Test func noTwoOfTheAnswerOverlap() {
        let cross = Box.merged([box(0, 40, 100, 10), box(40, 0, 10, 100), box(200, 0)], maxWaste: 0.01)
        #expect(cross == [box(0, 0, 100, 100), box(200, 0)])
        // The third joins two that were apart, and what they make reaches a fourth.
        #expect(Box.merged([box(0, 0), box(30, 0), box(15, 12), box(5, 5, 30, 3)], maxWaste: 0.01).count == 2)
    }

    @Test func aBoxHoldsAnotherAndHowMuchTheyShare() {
        #expect(box(0, 0).contains(box(2, 2, 5, 5)) && box(0, 0).contains(box(0, 0)) && !box(0, 0).contains(box(5, 5)))
        #expect(!box(0, 0).contains(box(2, 2, 0, 5)))
        #expect(box(0, 0).overlap(box(0, 0)) == 1 && box(0, 0).overlap(box(5, 0)) == 1.0 / 3)
        #expect(box(0, 0).overlap(box(10, 0)) == 0 && box(0, 0, 0, 0).overlap(box(0, 0, 0, 0)) == 0)
    }
}

@Suite struct BurstTests {
    private func change(_ at: Double, _ boxes: Box..., epoch: UInt64 = 1, whole: Bool = false) -> WindowChange {
        WindowChange(epoch: epoch, shownNs: ms(at), boxes: boxes, whole: whole)
    }
    private func burst() -> BurstCoalescer { BurstCoalescer(eventSettings.burst, framesPerSecond: 30) }          // still for 100 ms

    @Test func aChangeIsToldAtOnceAndItsEndOnceItIsStill() {
        var b = burst()
        #expect(b.deadlineNs == nil && b.settle(nowNs: ms(0)) == nil)
        #expect(b.took(change(0, box(0, 0))) == [.changed(change(0, box(0, 0)))])
        #expect(b.deadlineNs == ms(100) && b.settle(nowNs: ms(100) - 1) == nil)
        #expect(b.settle(nowNs: ms(100)) == .settled(change(0, box(0, 0))))
        #expect(b.deadlineNs == nil && b.settle(nowNs: ms(200)) == nil)
    }

    @Test func aSlowerStreamIsStillLater() {
        var b = burst()
        _ = b.took(change(0, box(0, 0)))
        b.rate(10)
        #expect(b.deadlineNs == ms(300))
    }

    @Test func aPlaceIsToldOnceABurstAndANewPlaceAtOnce() {
        var b = burst()
        _ = b.took(change(0, box(0, 0)))
        #expect(b.took(change(30, box(0, 0))) == [] && b.took(change(60, box(2, 2, 5, 5))) == [])
        #expect(b.took(change(90, box(0, 0), box(50, 50))) == [.changed(change(90, box(50, 50)))])
        #expect(b.settle(nowNs: ms(190)) == .settled(change(90, box(0, 0), box(50, 50))))
    }

    @Test func aWindowThatNeverStopsIsToldAsSettledAtTheLimit() {
        var b = burst(), told: [BurstEvent] = []
        for at in stride(from: 0.0, through: 510, by: 30) { told += b.took(change(at, box(0, 0))) }
        #expect(told == [.changed(change(0, box(0, 0))), .settled(change(480, box(0, 0))), .changed(change(510, box(0, 0)))])
        #expect(b.deadlineNs == ms(610))
    }

    @Test func aChangeAfterTheStillnessEndsTheOldBurstFirst() {
        var b = burst()
        _ = b.took(change(0, box(0, 0)))
        #expect(b.took(change(100, box(0, 0))) == [.settled(change(0, box(0, 0))), .changed(change(100, box(0, 0)))])
    }

    @Test func aFrameWithNoChangeOnlyLetsTimePass() {
        var b = burst()
        #expect(b.took(change(0)) == [] && b.deadlineNs == nil)
        _ = b.took(change(10, box(0, 0)))
        #expect(b.took(change(50)) == [] && b.deadlineNs == ms(110))
        #expect(b.took(change(110)) == [.settled(change(10, box(0, 0)))])
    }

    @Test func moreThanTheBoxesSayIsOneChangeOfTheWholeWindow() {
        var b = burst()
        #expect(b.took(change(0, box(0, 0), whole: true)) == [.changed(change(0, whole: true))])
        #expect(b.took(change(30, box(50, 50))) == [] && b.took(change(40, whole: true)) == [])
        #expect(b.settle(nowNs: ms(140)) == .settled(change(40, whole: true)))
        _ = b.took(change(200, box(0, 0)))
        #expect(b.took(change(230, whole: true)) == [.changed(change(230, whole: true))])
        #expect(b.settle(nowNs: ms(330)) == .settled(change(230, whole: true)))
    }

    @Test func anotherFilterDropsWhatWasOpenAndTheWindowIsReadAgain() {
        var b = burst()
        _ = b.took(change(0, box(0, 0)))
        #expect(b.took(change(30, box(0, 0), epoch: 2)) == [.changed(change(30, epoch: 2, whole: true))])
        #expect(b.settle(nowNs: ms(130)) == .settled(change(30, epoch: 2, whole: true)))
    }

    @Test func whatIsForgottenIsNotTold() {
        var b = burst()
        _ = b.took(change(0, box(0, 0)))
        b.forget()
        #expect(b.settle(nowNs: ms(900)) == nil)
    }

    @Test func aFrameShownBeforeTheLastDoesNotMoveTheEndBack() {
        var b = burst()
        _ = b.took(change(50, box(0, 0)))
        _ = b.took(change(20, box(0, 0)))
        #expect(b.deadlineNs == ms(150))
    }
}

@Suite struct RegionTests {
    private static let window = 100_000.0
    private final class Place {
        var history = RegionHistory(eventSettings)
        let at: Box
        init(_ at: Box = box(0, 0)) { self.at = at }
        func shows(_ hash: UInt64?, _ s: Double, spoken: Bool = false, typed: Bool = false) -> RegionKind {
            history.took(RegionLook(box: at, hash: hash, atNs: ms(s * 1000), spoken: spoken, typed: typed),
                         windowArea: RegionTests.window)
        }
    }

    @Test func theSamePixelsAreNoChange() {
        let p = Place()
        #expect(p.shows(1, 0) == .content && p.shows(1, 1) == .unchanged && p.shows(2, 2) == .content)
    }

    @Test func aCaretIsCyclicAndOnePictureItNeverShowedIsReadAtOnce() {
        let p = Place()
        #expect([1, 2, 1, 2, 1].enumerated().map { p.shows($1, Double($0) * 0.53) } ==
                [.content, .content, .content, .cyclic, .cyclic])
        #expect(p.shows(99, 3) == .content)                                                 // a banner over the spinner
        #expect(p.shows(1, 3.5) == .content && p.shows(2, 4) == .cyclic)
    }

    @Test func aPictureSeenLongAgoIsNew() {
        let p = Place()
        _ = p.shows(1, 0); _ = p.shows(2, 1)
        #expect(p.shows(1, 5.0) == .content && p.shows(2, 6.0) == .cyclic)                  // 5 s back: still known
        let q = Place()
        _ = q.shows(1, 0); _ = q.shows(2, 1)
        #expect(q.shows(1, 5.1) == .content && q.shows(2, 6.1) == .content)                 // both too long ago
    }

    @Test func passBecomingFailIsRead() {
        let p = Place()
        #expect(p.shows(0xAA55, 0) == .content && p.shows(0xAA5F, 7) == .content)
    }

    @Test func aClockIsPeriodicAndSaidNowAndThen() {
        let p = Place()
        let said = (0..<18).map { p.shows(UInt64($0 + 1), Double($0)) }
        #expect(said[..<5].allSatisfy { $0 == .content } && said[5] == .periodic(report: true))
        #expect(said[6..<15].allSatisfy { $0 == .periodic(report: false) } && said[15] == .periodic(report: true))
    }

    @Test func aChangeOffTheBeatIsReadAndTheBeatIsLearnedAgain() {
        let p = Place()
        for i in 0..<8 { _ = p.shows(UInt64(i + 1), Double(i)) }
        #expect(p.shows(50, 7.7) == .content && p.shows(51, 8.7) == .content)
        let late = Place()
        for i in 0..<8 { _ = late.shows(UInt64(i + 1), Double(i)) }
        #expect(late.shows(50, 8.15) == .periodic(report: false) && late.shows(51, 9.6) == .content)
    }

    @Test func aPlaceThatFellSilentKeepsNoBeat() {
        let p = Place()
        for i in 0..<7 { _ = p.shows(UInt64(i + 1), Double(i) * 80) }
        #expect(p.shows(50, 7 * 80) != .content && p.shows(51, 7 * 80 + 91) == .content)
        #expect(p.shows(52, 7 * 80 + 171) == .content)
    }

    @Test func smoothScrollingKeepsPerfectTimeAndIsNoClock() {
        let p = Place(box(0, 0, 50, 50))
        for i in 0..<60 { #expect(p.shows(UInt64(i + 1), Double(i) / 30) == .content) }
        let slow = Place()
        for i in 0..<12 { #expect(slow.shows(UInt64(i + 1), Double(i) * 0.25) == .content) }     // four a second, still a video's
    }

    @Test func theSpreadIsTheStandardDeviationOverTheMean() {
        var beat = Beat()
        #expect(beat.spread == .infinity)
        for gap in [2.0, 4, 4, 4, 5, 5, 7, 9] { beat.add(gap) }
        #expect(beat.count == 8 && abs(beat.mean - 5) < 1e-12 && abs(beat.spread - 0.4) < 1e-12)
        #expect(beat.fits(6, 0.2) && beat.fits(4, 0.2) && !beat.fits(6.01, 0.2))
        var still = Beat(); still.add(0)
        #expect(still.spread == .infinity)
    }

    /// Each change is near the beat, and together they keep none.
    @Test func aPlaceThatSwingsAboutItsMeanIsNoClock() {
        let p = Place()
        var at = 0.0
        for i in 0..<14 { #expect(p.shows(UInt64(i + 1), at) == .content); at += i % 2 == 0 ? 1 : 1.37 }
    }

    @Test func aPlaceThatIsReadAgainIsReportedAnewAsAClock() {
        let p = Place()
        for i in 0..<7 { _ = p.shows(UInt64(i + 1), Double(i)) }
        #expect(p.shows(90, 6.5) == .content)
        let said = (1..<7).map { p.shows(UInt64(100 + $0), 6.5 + Double($0) * 0.5) }
        #expect(said.filter { $0 == .periodic(report: true) }.count == 1)
    }

    @Test func aSlowerRateThanAVideosMayBeAClock() {
        let p = Place()
        let said = (0..<8).map { p.shows(UInt64($0 + 1), Double($0) * 0.4) }
        #expect(said.last == .periodic(report: false))
    }

    @Test func anUnevenPlaceNeverHasABeat() {
        let p = Place()
        var at = 0.0
        for (i, gap) in [1, 1.6, 0.7, 1.9, 0.5, 1.5, 0.8, 1.8, 0.6].enumerated() {
            #expect(p.shows(UInt64(i + 1), at) == .content)
            at += gap
        }
    }

    @Test func typingIsAlwaysReadHoweverSteady() {
        let p = Place()
        for i in 0..<12 { #expect(p.shows(UInt64(i + 1), Double(i) * 0.2, typed: true) == .content) }
        let q = Place()
        for i in 0..<12 { #expect(q.shows(UInt64(i % 2 + 1), Double(i) * 0.5, typed: true) == .content) }
    }

    @Test func whatWasTypedDoesNotCountTowardsACycle() {
        let p = Place()
        _ = p.shows(1, 0); _ = p.shows(2, 0.3); _ = p.shows(1, 0.6, typed: true)
        #expect(p.shows(2, 1) == .content && p.shows(1, 1.7) == .cyclic)
    }

    @Test func whatAccessibilitySpeaksOfIsNotAClock() {
        let p = Place()
        for i in 0..<12 { #expect(p.shows(UInt64(i + 1), Double(i), spoken: true) == .content) }
    }

    private func video(_ p: Place, _ frames: Range<Int>, fps: Double, hash: (Int) -> UInt64 = { UInt64($0 + 1) }) -> [RegionKind] {
        frames.map { p.shows(hash($0), Double($0) / fps) }
    }

    @Test func aLargePlaceThatKeepsMovingIsMediaAndItsBoxIsTakenOut() {
        let p = Place(box(0, 0, 200, 50))                                                   // a tenth of the window
        let said = video(p, 0..<100, fps: 20)
        #expect(said[39] != .media(report: true) && said[40] == .media(report: true) && p.history.playing == [p.at])
        #expect(said[41..<80].allSatisfy { $0 == .media(report: false) } && said[80] == .media(report: true))
    }

    @Test func aSmallSlowOrRepeatingPlaceIsNotMedia() {
        for (at, fps, hash) in [(box(0, 0, 199, 50), 20.0, { UInt64($0 + 1) }), (box(0, 0, 200, 50), 7, { UInt64($0 + 1) }),
                                (box(0, 0, 200, 50), 20, { UInt64($0 % 4 + 1) })] as [(Box, Double, (Int) -> UInt64)] {
            let p = Place(at)
            _ = video(p, 0..<100, fps: fps, hash: hash)
            #expect(p.history.playing == [])
        }
    }

    @Test func whatIsMostlySeenBeforeIsNoVideo() {
        let p = Place(box(0, 0, 200, 50))
        _ = video(p, 0..<100, fps: 20) { $0 % 2 == 0 ? 1 : UInt64($0 + 1) }                      // half of it is one picture
        #expect(p.history.playing == [])
    }

    @Test func mediaLastsDownToTheLowerRateAndEndsBelowIt() {
        let p = Place(box(0, 0, 200, 50))
        _ = video(p, 0..<60, fps: 20)
        var at = 60 / 20.0
        for i in 0..<20 { at += 0.2; _ = p.shows(UInt64(1000 + i), at) }                       // five a second
        #expect(p.history.playing == [p.at])
        for i in 0..<8 { at += 0.5; _ = p.shows(UInt64(2000 + i), at) }                        // two a second
        #expect(p.history.playing == [])
    }

    @Test func aPageThatSpeaksOrIsTypedIntoIsNoVideo() {
        for typed in [false, true] {
            let p = Place(box(0, 0, 200, 50))
            _ = video(p, 0..<60, fps: 20)
            #expect(p.shows(5000, 3.01, spoken: !typed, typed: typed) == .content && p.history.playing == [])
            #expect(p.shows(5001, 3.06) == .content)
        }
    }

    @Test func whatIsHeldBackLeavesNothingBehind() {
        let p = Place()
        _ = p.shows(1, 0); _ = p.shows(2, 1); _ = p.shows(1, 2)
        #expect(p.shows(nil, 3) == .withheld)
        #expect(p.shows(1, 3.5) == .content && p.shows(2, 4) == .content)                   // not "unchanged", not "seen"
    }

    @Test func aPlaceIsKnownAgainWhenMostOfItIsTheSame() {
        var h = RegionHistory(eventSettings)
        func shows(_ b: Box, _ hash: UInt64) -> RegionKind { h.took(RegionLook(box: b, hash: hash, atNs: ms(0)), windowArea: 1000) }
        _ = shows(box(0, 0), 1)
        #expect(shows(box(0, 0, 20, 10), 2) == .content && h.count == 1)                    // half of the union
        #expect(shows(box(0, 0, 9, 10), 1) == .content && h.count == 2)
        #expect(shows(box(0, 0, 10, 10), 1) == .unchanged && h.count == 2)                  // the nearest of the two
    }

    @Test func thePlaceSeenLeastRecentlyIsLetGoAndPicturesToo() {
        var h = RegionHistory(eventSettings)
        func shows(_ x: Double, _ hash: UInt64, _ s: Double) -> RegionKind {
            h.took(RegionLook(box: box(x, 0), hash: hash, atNs: ms(s * 1000)), windowArea: 1000)
        }
        for i in 0..<4 { _ = shows(Double(i) * 100, 1, Double(i)) }
        _ = shows(0, 1, 5)
        _ = shows(900, 1, 6)
        #expect(h.count == 4 && shows(0, 1, 7) == .unchanged && shows(100, 1, 8) == .content)
        let p = Place()
        for i in 0..<9 { _ = p.shows(UInt64(i + 1), Double(i) * 0.3 + Double(i * i) * 0.03) }
        #expect(p.shows(1, 4.4) == .content && p.shows(3, 4.45) == .content && p.shows(4, 4.5) == .cyclic)   // 1 was let go
    }

    @Test func aPlaceSomethingCameUpOverIsLearnedAgain() {
        var h = RegionHistory(eventSettings)
        for x in [0.0, 100] { _ = h.took(RegionLook(box: box(x, 0), hash: 1, atNs: ms(0)), windowArea: 1000) }
        h.forget(under: box(5, 5))
        #expect(h.count == 1 && h.took(RegionLook(box: box(100, 0), hash: 1, atNs: ms(1)), windowArea: 1000) == .unchanged)
        h.forget()
        #expect(h.count == 0)
    }
}
