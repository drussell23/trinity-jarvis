//  From pictures to what is told, with pictures that are only numbers.

import Foundation
import Testing
@testable import JARVISSight

struct Shown: Picture {
    let desk: Desk, seen: UInt64?, noise: Bool
    func hash(_ place: Box) -> UInt64? { desk.hashed.append(place); return seen }
    func isNoise(_ place: Box, levels: Int) -> Bool { noise && levels == 2 }
    func keep(_ place: Box) { desk.kept.append(place) }
}

final class Desk: @unchecked Sendable {
    var kept: [Box] = []
    var now = ms(0)
    var told: [ScreenDelta] = []
    var timers: [(ms: Double, work: @Sendable () -> Void)] = []
    var hashed: [Box] = []
    var watch: ChangeWatch!

    var asks = 0

    /// *hides*: nothing is hidden, and that is known, unless the test says what is.
    init(_ settings: EventSettings = eventSettings, hides: HiddenSet? = HiddenSet(number: 1, readNs: 0, secureInput: false, places: [])) {
        watch = ChangeWatch(settings, framesPerSecond: 30, clock: { [unowned self] in now },
                            after: { [unowned self] in timers.append(($0, $1)) }, tell: { [unowned self] in told.append($0) }, ask: { [unowned self] in asks += 1 })
        if let hides { watch.hide(hides) }
    }

    func drew(_ at: Double, _ boxes: Box..., hash: UInt64?, epoch: UInt64 = 1, whole: Bool = false, noise: Bool = false) {
        now = ms(at)
        let change = WindowChange(epoch: epoch, shownNs: ms(at), boxes: boxes, whole: whole)
        watch.drew(DrawnChange(change: change, width: 1000, height: 100), Shown(desk: self, seen: hash, noise: noise))
    }

    func ring(at: Double) { now = ms(at); timers.removeFirst().work() }
    var kinds: [ScreenDelta.Kind] { told.map(\.kind) }
}

@Suite struct ChangeWatchTests {
    @Test func aChangeIsToldThenItsEndWhenTheTimerSaysTheScreenIsStill() {
        let d = Desk()
        d.drew(0, box(0, 0), box(12, 0), hash: 1)
        #expect(d.hashed == [box(0, 0, 22, 10)] && d.kinds == [.changed] && d.told[0].change.boxes == [box(0, 0, 22, 10)])
        #expect(d.timers.map(\.ms) == [100])
        d.drew(60, box(0, 0), box(12, 0), hash: 2)
        #expect(d.timers.count == 1 && d.kinds == [.changed])
        d.ring(at: 100)                                                       // it changed again meanwhile: 60 ms to go
        #expect(d.kinds == [.changed] && d.timers.map(\.ms) == [60])
        d.ring(at: 160)
        #expect(d.kinds == [.changed, .settled] && d.timers.isEmpty && d.told[1].change.shownNs == ms(60))
    }

    @Test func aTimerThatIsLateIsAskedForAtOnce() {
        let d = Desk()
        d.drew(0, box(0, 0), hash: 1)
        d.ring(at: 0)
        d.now = ms(500)
        d.watch.rate(10)
        d.timers.removeAll()
        d.drew(500, hash: 2)
        #expect(d.kinds == [.changed, .settled])
    }

    @Test func aPictureThatComesAfterItsBurstWasOverIsLookedAtAtOnce() {
        let d = Desk()
        d.now = ms(900)
        let change = WindowChange(epoch: 1, shownNs: ms(0), boxes: [box(0, 0)])
        d.watch.drew(DrawnChange(change: change, width: 1000, height: 100), Shown(desk: d, seen: 1, noise: false))
        #expect(d.timers.map(\.ms) == [0])
    }

    @Test func pixelsThatDidNotChangeAreNotTold() {
        let d = Desk()
        d.drew(0, box(0, 0), hash: 1); d.ring(at: 100)
        d.drew(200, box(0, 0), hash: 1); d.drew(300, box(0, 0), hash: nil)
        #expect(d.kinds == [.changed, .settled] && d.timers.isEmpty)
    }

    /// macOS delivers a settled window again, off by a level or two.
    @Test func theSourcesNoiseIsNotToldAndIsNotWhatIsComparedWithNext() {
        let d = Desk()
        d.drew(0, box(0, 0), hash: 1, noise: true)                            // the first under its filter: nothing to compare with
        #expect(d.kinds == [.changed] && d.kept == [box(0, 0)])
        d.ring(at: 100)
        d.drew(1000, box(0, 0), hash: 2, noise: true)
        #expect(d.kinds == [.changed, .settled] && d.kept.count == 1 && d.hashed.count == 1 && d.timers.isEmpty)
        d.drew(1100, box(0, 0), hash: 2)
        #expect(d.kinds.last == .changed && d.kept.count == 2)
        d.drew(1110, box(0, 0), hash: 2)
        #expect(d.kept.count == 2)
    }

    @Test func aWholePictureIsHashedWholeAndToldOnlyWhenItDiffers() {
        let d = Desk()
        d.drew(0, box(0, 0), hash: 1, whole: true)
        #expect(d.hashed == [box(0, 0, 1000, 100)] && d.told[0].change.whole && d.told[0].change.boxes == [])
        d.ring(at: 100)
        d.drew(200, box(0, 0), hash: 1, whole: true)
        #expect(d.kinds == [.changed, .settled])
        d.drew(300, box(0, 0), hash: 1, epoch: 2, whole: true)                // another filter: seen anew
        #expect(d.kinds == [.changed, .settled, .changed] && d.told[2].change.epoch == 2)
    }

    @Test func aCaretWakesNobodyOnceItIsKnown() {
        let d = Desk()
        for i in 0..<40 { d.drew(Double(i) * 530, box(0, 0, 2, 16), hash: UInt64(i % 2 + 1)); if !d.timers.isEmpty { d.ring(at: Double(i) * 530 + 100) } }
        #expect(d.kinds == [.changed, .settled, .changed, .settled, .changed, .settled])
    }

    @Test func aClockIsToldAsAClockNowAndThen() {
        let d = Desk()
        for i in 0..<18 { d.drew(Double(i) * 1000, box(0, 0), hash: UInt64(i + 1)); if !d.timers.isEmpty { d.ring(at: Double(i) * 1000 + 100) } }
        #expect(d.kinds.filter { $0 == .periodic }.count == 2 && d.kinds.filter { $0 == .changed }.count == 5)
        #expect(d.told.last { $0.kind == .periodic }?.change == WindowChange(epoch: 1, shownNs: ms(15000), boxes: [box(0, 0)]))
    }

    @Test func wordsBesideAVideoAreToldAndTheVideoIsNot() {
        let d = Desk(), video = box(0, 0, 200, 100)
        for i in 0..<60 { d.drew(Double(i) * 50, video, hash: UInt64(i + 1)) }
        d.now = ms(2950); while !d.timers.isEmpty { d.ring(at: 3400) }
        d.told.removeAll(); d.hashed.removeAll()
        d.drew(3000, box(10, 10), box(50, 50), box(400, 0), hash: 900)        // two parts of the video, and one beside it
        #expect(d.hashed == [video, box(400, 0)])
        #expect(d.kinds == [.changed] && d.told[0].change.boxes == [box(400, 0)])
    }
}

@Suite struct OutboxTests {
    private func delta(_ kind: ScreenDelta.Kind, _ boxes: Box..., epoch: UInt64 = 1, whole: Bool = false) -> ScreenDelta {
        ScreenDelta(kind, WindowChange(epoch: epoch, shownNs: 5, boxes: boxes, whole: whole))
    }
    private func seqs(_ said: [String: Any]?) -> [UInt64] { (said?["events"] as? [[String: Any]] ?? []).map { $0["seq"] as! UInt64 } }

    @Test func whatWaitsIsToldOnceWithWhatIsKnownOfIt() {
        var o = Outbox(eventSettings.outbox)
        #expect(o.take(nowNs: 9) == nil)
        o.add(delta(.changed, box(1, 2, 3, 4)))
        let said = o.take(nowNs: 9)
        let event = (said?["events"] as? [[String: Any]])?.first
        #expect(said?["type"] as? String == "changes" && said?["emitted_ns"] as? UInt64 == 9 && said?["lagged"] == nil)
        #expect(said?["provenance"] as? String == "UNTRUSTED_SCREEN")
        #expect(event?["kind"] as? String == "changed" && event?["epoch"] as? UInt64 == 1 && event?["whole"] as? Bool == false)
        #expect(event?["boxes"] as? [[Double]] == [[1, 2, 3, 4]] && event?["display_time_ns"] as? UInt64 == 5)
        #expect(o.take(nowNs: 9) == nil)
    }

    @Test func aNewerWordReplacesOnlyWhatItCovers() {
        var o = Outbox(eventSettings.outbox)
        o.add(delta(.changed, box(0, 0))); o.add(delta(.changed, box(50, 0))); o.add(delta(.settled, box(0, 0)))
        o.add(delta(.changed, box(0, 0, 20, 20)))
        #expect(seqs(o.take(nowNs: 0)) == [2, 3, 4])
        o.add(delta(.changed, box(0, 0), box(50, 0))); o.add(delta(.changed, box(0, 0)))
        o.add(delta(.changed, box(0, 0), epoch: 2))
        #expect(seqs(o.take(nowNs: 0)) == [5, 6, 7])
        o.add(delta(.changed, box(0, 0))); o.add(delta(.changed, whole: true)); o.add(delta(.changed, box(0, 0, 900, 900)))
        #expect(seqs(o.take(nowNs: 0)) == [9, 10])
    }

    @Test func pastTheLimitTheOldestSettledGoesFirstAndTheLossIsSaidOnce() {
        var o = Outbox(eventSettings.outbox)
        for (i, kind) in [ScreenDelta.Kind.changed, .settled, .changed, .settled].enumerated() { o.add(delta(kind, box(Double(i) * 50, 0))) }
        o.add(delta(.changed, box(500, 0)))
        var said = o.take(nowNs: 0), lagged = said?["lagged"] as? [String: Any]
        #expect(seqs(said) == [1, 3, 4, 5] && lagged?["dropped"] as? Int == 1 && lagged?["since_seq"] as? UInt64 == 1)
        for i in 0..<6 { o.add(delta(.changed, box(Double(i) * 50, 0))) }
        said = o.take(nowNs: 0); lagged = said?["lagged"] as? [String: Any]
        #expect(seqs(said) == [8, 9, 10, 11] && lagged?["dropped"] as? Int == 2 && lagged?["since_seq"] as? UInt64 == 5)
        o.add(delta(.changed, box(0, 0)))
        #expect(o.take(nowNs: 0)?["lagged"] == nil)
    }

    @Test func theLossIsFromTheEarliestThatIsMissing() {
        var o = Outbox(eventSettings.outbox)
        for i in 0..<4 { o.add(delta(i == 3 ? .settled : .changed, box(Double(i) * 50, 0))) }
        o.add(delta(.changed, box(500, 0))); o.add(delta(.changed, box(600, 0)))          // 4 goes, then 1
        #expect((o.take(nowNs: 0)?["lagged"] as? [String: Any])?["since_seq"] as? UInt64 == 0)
    }

    @Test func itsSizeIsBoundedToo() {
        var o = Outbox(.init(maxEvents: 100, maxBytes: 400))
        for i in 0..<50 { o.add(delta(.changed, box(Double(i) * 50, 0))) }
        let said = o.take(nowNs: 0)
        #expect((2...4).contains(seqs(said).count) && seqs(said).last == 50)
        for i in 0..<3 { o.add(delta(.changed, box(Double(i) * 50, 0))) }
        #expect(seqs(o.take(nowNs: 0)).count >= 2)                                          // the room came back
        o.add(ScreenDelta(.changed, WindowChange(epoch: 1, shownNs: 0, boxes: (0..<200).map { box(Double($0) * 50, 0) })))
        let tooLarge = o.take(nowNs: 0)
        #expect(seqs(tooLarge) == [] && (tooLarge?["lagged"] as? [String: Any])?["dropped"] as? Int == 1)
    }

    @Test func whatFitsExactlyIsKeptEveryTime() throws {
        let one = delta(.changed, box(0, 0))
        let size = try JSONSerialization.data(withJSONObject: one.json(1)).count
        var o = Outbox(.init(maxEvents: 9, maxBytes: size))
        for _ in 0..<2 {
            o.add(one)
            #expect(o.take(nowNs: 0)?["lagged"] == nil)
            o.add(one); o.forget(); o.add(one)
            #expect(o.take(nowNs: 0)?["lagged"] == nil)
        }
        o = Outbox(.init(maxEvents: 9, maxBytes: size - 1))
        o.add(one)
        #expect(o.take(nowNs: 0)?["lagged"] != nil)
    }

    @Test func aWholeChangeCoversEveryPlace() {
        #expect(delta(.changed, box(0, 0)).isCovered(by: delta(.changed, whole: true)))
        #expect(!delta(.changed, whole: true).isCovered(by: delta(.changed, box(0, 0))))
        #expect(!delta(.changed, box(0, 0)).isCovered(by: delta(.settled, whole: true)))
    }

    @Test func whatIsForgottenIsNeitherToldNorMissed() {
        var o = Outbox(eventSettings.outbox)
        for i in 0..<6 { o.add(delta(.changed, box(Double(i) * 50, 0))) }
        o.forget()
        #expect(o.take(nowNs: 0) == nil)
    }
}
