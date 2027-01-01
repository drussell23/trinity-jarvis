//  When the sight stream may be believed (Lifecycle.swift). Pure: no screen,
//  no clock, no capture.

import Testing
@testable import JARVISSight

private let opening = StreamMark(stream: 1, epoch: 0)
private let first = StreamMark(stream: 1, epoch: 1)
private let refiltered = StreamMark(stream: 1, epoch: 2)
private let reopening = StreamMark(stream: 2, epoch: 0)
private let restarted = StreamMark(stream: 2, epoch: 1)
private let settings = SeedSettings(frameTimeoutMs: 900, delayMs: 120)

private func asked(_ mark: StreamMark = opening) -> SightLifecycle {
    var life = SightLifecycle(settings: settings)
    _ = life.handle(.asked(mark))
    return life
}

private func begun(_ mark: StreamMark = first, tightening: Bool = false) -> SightLifecycle {
    var life = asked(StreamMark(stream: mark.stream, epoch: 0))
    _ = life.handle(.began(mark, tightening: tightening))
    return life
}

@Suite struct LifecycleTests {
    @Test func aStreamWaitsForItsFirstPicture() {
        var life = SightLifecycle(settings: settings)
        #expect(life.state == .ready)
        #expect(life.handle(.asked(opening)) == [])
        #expect(life.state == .applying(opening))
        #expect(life.handle(.began(first, tightening: false))
                == [.seedAfter(first, ms: 120), .giveUpAfter(first, ms: 900)])
        #expect(life.state == .seekingSeed(first))
        #expect(life.handle(.frame(first)) == [])
        #expect(life.state == .live(first))
    }

    /// What just became forbidden must leave the picture at once.
    @Test func aTighterFilterSeedsWithoutWaiting() {
        var life = asked()
        #expect(life.handle(.began(first, tightening: true)) == [.takeSeed(first), .giveUpAfter(first, ms: 900)])
    }

    @Test func aStillScreenIsSeededOnceAndOnlyWhileWaiting() {
        var life = begun()
        #expect(life.handle(.seedDue(first)) == [.takeSeed(first)])
        #expect(life.state == .seekingSeed(first))              // asking is not having
        _ = life.handle(.frame(first))
        #expect(life.handle(.seedDue(first)) == [])
    }

    @Test func noPictureInTimeIsSaidAndStopsTheStream() {
        var life = begun()
        #expect(life.handle(.gaveUp(first)) == [.stopStream])
        #expect(life.state == .failed(.stillScreenNoSeed))
    }

    @Test func aLiveStreamHasNoDeadline() {
        var life = begun()
        _ = life.handle(.frame(first))
        #expect(life.handle(.gaveUp(first)) == [])
        #expect(life.state == .live(first))
    }

    /// The old picture shows what the old filter let through.
    @Test func aNewFilterIsNotLiveUntilItsOwnPicture() {
        var life = begun()
        _ = life.handle(.frame(first))
        #expect(life.handle(.asked(first)) == [])
        #expect(life.state == .applying(first))                 // no longer live, from the asking on
        #expect(life.handle(.frame(first)) == [])
        #expect(life.handle(.began(refiltered, tightening: false))
                == [.seedAfter(refiltered, ms: 120), .giveUpAfter(refiltered, ms: 900)])
        for late: SightEvent in [.frame(first), .seedDue(first), .gaveUp(first)] {
            #expect(life.handle(late) == [])
            #expect(life.state == .seekingSeed(refiltered))
        }
        _ = life.handle(.frame(refiltered))
        #expect(life.state == .live(refiltered))
    }

    /// The picture and the confirmation come on different queues.
    @Test func aPictureThatOvertakesItsConfirmationCounts() {
        var life = asked()
        #expect(life.handle(.frame(first)) == [])
        #expect(life.state == .applying(opening))               // not believed before the confirmation
        #expect(life.handle(.began(first, tightening: true)) == [])
        #expect(life.state == .live(first))
        _ = life.handle(.asked(first))                          // and it proves nothing for the next filter
        #expect(!life.handle(.began(refiltered, tightening: false)).isEmpty)
        #expect(life.state == .seekingSeed(refiltered))
    }

    @Test func onlyWhatWasAskedForCanBegin() {
        var life = begun()
        #expect(life.handle(.began(refiltered, tightening: false)) == [])
        #expect(life.state == .seekingSeed(first))
        _ = life.handle(.asked(first))
        for wrong in [first, restarted] {
            #expect(life.handle(.began(wrong, tightening: false)) == [])
            #expect(life.state == .applying(first))
        }
    }

    @Test func aStartThatFailsSaysWhy() {
        var life = asked()
        #expect(life.handle(.failed(opening, .permissionMissing)) == [.stopStream])
        #expect(life.state == .failed(.permissionMissing))
    }

    @Test(arguments: [true, false]) func aPictureFromAFilterNobodyConfirmedStopsTheStream(live: Bool) {
        var life = begun()
        if live { _ = life.handle(.frame(first)) }
        #expect(life.handle(.frame(refiltered)) == [.stopStream])
        #expect(life.state == .failed(.ringEpochMismatch))
    }

    @Test(arguments: SightReason.allCases) func aFailureKeepsItsReason(reason: SightReason) {
        var life = begun()
        #expect(life.handle(.failed(first, reason)) == [.stopStream])
        #expect(life.state == .failed(reason))
        for late: SightEvent in [.frame(first), .gaveUp(first), .seedDue(first), .failed(first, .streamError),
                                 .asked(first), .asked(reopening), .began(refiltered, tightening: false)] {
            #expect(life.handle(late) == [])                    // the first reason stands until it is stopped
            #expect(life.state == .failed(reason))
        }
    }

    @Test func aFailureOfAnOlderStreamIsNotThisOnes() {
        var life = begun(restarted)
        #expect(life.handle(.failed(first, .streamError)) == [])
        #expect(life.state == .seekingSeed(restarted))
    }

    /// Stopped, then started: nothing left over from the first may count.
    @Test func aStoppedStreamsLeftoversCountForNothing() {
        var life = begun()
        _ = life.handle(.frame(first))
        #expect(life.handle(.stop) == [.stopStream])
        #expect(life.state == .ready)
        #expect(life.handle(.stop) == [])                       // nothing to stop
        for late: SightEvent in [.frame(first), .frame(restarted), .seedDue(first), .gaveUp(first),
                                 .failed(first, .streamError), .asked(opening), .asked(first),
                                 .began(first, tightening: false)] {
            #expect(life.handle(late) == [])
            #expect(life.state == .ready)
        }
        _ = life.handle(.asked(reopening))
        #expect(!life.handle(.began(restarted, tightening: false)).isEmpty)
        #expect(life.handle(.frame(first)) == [])
        #expect(life.state == .seekingSeed(restarted))
    }

    @Test func aFailedStreamStartsAgainOnceStopped() {
        var life = begun()
        _ = life.handle(.failed(first, .streamError))
        #expect(life.handle(.stop) == [])                       // its stream is already stopped
        #expect(life.state == .ready)
        _ = life.handle(.asked(reopening))
        #expect(!life.handle(.began(restarted, tightening: false)).isEmpty)
    }

    @Test func aMarkOrdersByStreamThenFilter() {
        #expect(first < refiltered && refiltered < restarted && !(restarted < first) && !(first < first))
    }
}

@Suite struct SeedSettingsTests {
    @Test func theTwoLimitsAreRead() throws {
        #expect(try SeedSettings(["seed_frame_timeout_ms": 900, "post_filter_seed_delay_ms": 0])
                == SeedSettings(frameTimeoutMs: 900, delayMs: 0))
    }

    @Test(arguments: ["seed_frame_timeout_ms", "post_filter_seed_delay_ms"]) func aMissingLimitIsNamed(key: String) {
        var given: [String: Any] = ["seed_frame_timeout_ms": 900, "post_filter_seed_delay_ms": 120]
        given[key] = nil
        #expect(throws: SettingRefused(key)) { try SeedSettings(given) }
        for wrong: Any in [true, "900", -1, Double.nan, Double.infinity] {
            given[key] = wrong
            #expect(throws: SettingRefused(key)) { try SeedSettings(given) }
        }
    }

    /// A seed asked for after the deadline can never arrive in time.
    @Test func theDelayFitsInsideTheDeadline() {
        for (timeout, delay) in [(0, 0), (120, 120), (100, 120)] {
            #expect(throws: SettingRefused("post_filter_seed_delay_ms")) {
                try SeedSettings(["seed_frame_timeout_ms": timeout, "post_filter_seed_delay_ms": delay])
            }
        }
    }
}
