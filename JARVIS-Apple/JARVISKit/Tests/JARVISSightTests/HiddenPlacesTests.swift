//  What is held back: which places, in which pictures, and what is said of them.

import Foundation
import Testing
@testable import JARVISSight

private let field = box(100, 0, 50, 20)

private func hidden(n number: UInt64 = 1, at readMs: Double = 0, secret: Bool = false,
                    _ places: [(Box, Withheld)] = []) -> HiddenSet {
    HiddenSet(number: number, readNs: ms(readMs), secureInput: secret, places: places.map { .init(box: $0.0, why: $0.1) })
}

private let brief: EventSettings = {
    var said = given
    said["hidden"] = ["max_age_ms": 50, "answer_ms": 200]
    return try! EventSettings(said)
}()

private func wire(_ over: [String: Any?] = [:]) -> [String: Any] {
    let whole: [String: Any] = ["number": 3, "read_ns": 5, "secure_input": false,
                                "places": [["box": [1, 2, 3, 4.5], "why": "password_field"] as [String: Any]]]
    return over.reduce(into: whole) { $0[$1.key] = $1.value }
}

@Suite struct HiddenPlacesTests {
    @Test func aHiddenPlaceIsNotLookedAtAndOnlyThatItChangedIsSaid() {
        let d = Desk(hides: hidden([(field, .passwordField)]))
        d.drew(10, box(110, 5, 2, 10), box(400, 0), hash: 1)
        #expect(d.hashed == [box(400, 0)] && d.kept == [box(400, 0)])
        #expect(d.kinds == [.changed, .withheld] && d.told[0].change.boxes == [box(400, 0)])
        #expect(d.told[1].change == WindowChange(epoch: 1, shownNs: ms(10), boxes: [box(110, 5, 2, 10)]))
        #expect(d.told[0].why == nil && d.told[1].why == .passwordField)
        #expect(d.told[1].json(4)["why"] as? String == "password_field" && d.told[0].json(4)["why"] == nil)
    }

    @Test func aPlaceBesideItIsToldOnItsOwnThoughTheyWouldHaveBeenJoined() {
        let d = Desk(hides: hidden([(field, .passwordField)]))
        d.drew(10, box(140, 0), box(152, 0), hash: 1)
        #expect(d.told[0].change.boxes == [box(152, 0)] && d.told[1].change.boxes == [box(140, 0)])
        let edge = Desk(hides: hidden([(field, .passwordField)]))
        edge.drew(10, box(150, 0), hash: 1)                                    // it touches the edge
        #expect(edge.kinds == [.withheld] && edge.hashed.isEmpty)
    }

    @Test func aWholePictureThatShowsOneIsHeldBackWhole() {
        let d = Desk(hides: hidden([(field, .protectedApp)]))
        d.drew(10, box(0, 0), hash: 1, whole: true)
        #expect(d.kinds == [.withheld] && d.told[0].change.whole && d.told[0].why == .protectedApp && d.hashed.isEmpty)
    }

    @Test func whileSomethingIsTypedInSecretEverythingIs() {
        let d = Desk(hides: hidden(secret: true, [(field, .passwordField)]))
        d.drew(10, box(400, 0), hash: 1)
        #expect(d.kinds == [.withheld] && d.told[0].why == .secureInput && d.hashed.isEmpty)
    }

    @Test func itIsSaidOnceABurstForEachReason() {
        let d = Desk(hides: hidden([(field, .passwordField), (box(300, 0, 50, 20), .notKnown)]))
        for at in [0.0, 30, 60] { d.drew(at, box(110, 0), box(310, 0), hash: 1) }
        #expect(d.told.map(\.why) == [.passwordField, .notKnown] && d.timers.isEmpty)
        d.watch.rate(10)                                                       // still for 300 ms now ends a burst
        d.drew(300, box(110, 0), hash: 1)
        #expect(d.told.count == 2)
        d.drew(700, box(110, 0), hash: 1)
        #expect(d.told.map(\.why) == [.passwordField, .notKnown, .passwordField])
    }

    @Test func whatWasLearnedOfAPlaceIsLetGoWhenItIsHidden() {
        for later in [hidden(n: 2, at: 100, [(box(0, 0), .passwordField)]), hidden(n: 2, at: 100, secret: true)] {
            let d = Desk()
            d.drew(0, box(0, 0), hash: 1); d.ring(at: 100)
            d.watch.hide(later)
            d.watch.hide(hidden(n: 3, at: 200))
            d.drew(300, box(0, 0), hash: 1)                                    // the same picture: not known any more
            #expect(d.kinds == [.changed, .settled, .changed])
        }
    }

    // MARK: - when what is hidden is not known

    @Test func aPictureWaitsForWhatIsHiddenToBeReadAgainAndIsThenTold() {
        let d = Desk(brief, hides: hidden())
        d.drew(50, box(0, 0), hash: 1)
        #expect(d.kinds == [.changed] && d.asks == 0)                          // read 50 ms ago: it still speaks for it
        d.ring(at: 150)
        d.drew(1000, box(0, 0), hash: 2)
        #expect(d.kinds == [.changed, .settled] && d.asks == 1 && d.timers.map(\.ms) == [200] && d.kept.count == 1)
        d.watch.hide(hidden(at: 1005))
        #expect(d.kinds == [.changed, .settled, .changed] && d.told[2].change.shownNs == ms(1000))
        d.ring(at: 1200)
        #expect(d.kinds == [.changed, .settled, .changed, .settled])
    }

    @Test func aPictureIsHeldBackByWhatWasReadAfterItToo() {
        let d = Desk(brief, hides: hidden())
        d.drew(1000, box(110, 0), box(400, 0), hash: 1)
        d.watch.hide(hidden(n: 2, at: 1005, [(field, .passwordField)]))
        #expect(d.told.map(\.kind) == [.changed, .withheld] && d.told[1].why == .passwordField)
        d.watch.hide(hidden(n: 3, at: 1010))
        d.drew(1007, box(120, 0), hash: 2)                                     // shown while it was still hidden
        #expect(d.told.count == 3 && d.told[2].why == .passwordField && d.told[2].change.boxes == [box(120, 0)])
        d.drew(1300, box(120, 0), hash: 2)
        #expect(d.asks == 2 && d.told.count == 3)
    }

    @Test func whenNobodyAnswersItIsHeldBack() {
        let d = Desk(brief, hides: nil)
        d.drew(1000, box(0, 0), hash: 1)
        d.drew(1100, box(400, 0), hash: 1)
        #expect(d.told.isEmpty && d.asks == 1)                                 // asked once
        d.ring(at: 1200)
        #expect(d.told.map(\.why) == [.outOfDate] && d.told[0].change.boxes == [box(0, 0)] && d.timers.map(\.ms) == [100])
        d.drew(1200, box(800, 0), hash: 1)
        #expect(d.asks == 2)                                                   // and again, once the answer is overdue
        d.ring(at: 1300); d.ring(at: 1400)
        #expect(d.kinds == [.withheld, .withheld, .withheld] && d.kept.isEmpty)
    }

    @Test func onceAnsweredItIsAskedAgainAsSoonAsItIsNeeded() {
        let d = Desk(brief, hides: hidden())
        d.drew(1000, box(0, 0), hash: 1)
        d.watch.hide(hidden(at: 1005))
        d.drew(1100, box(0, 0), hash: 2)
        #expect(d.asks == 2)
    }

    @Test func theTimerIsForWhicheverComesFirst() {
        let d = Desk(brief, hides: hidden())
        d.drew(0, box(0, 0), hash: 1); d.drew(50, box(0, 0), hash: 2); d.drew(60, box(0, 0), hash: 3)
        d.ring(at: 100)
        #expect(d.timers.map(\.ms) == [50])                                    // the burst's end, before the wait's
    }

    @Test func aNewRateCountsForTheBurstsThatComeAfterIt() {
        let d = Desk(hides: hidden([(field, .passwordField)]))
        d.watch.rate(10)
        d.drew(0, box(400, 0), hash: 1)
        #expect(d.timers.map(\.ms) == [300])
        d.drew(1, box(110, 0), hash: 1); d.drew(290, box(110, 0), hash: 1)
        #expect(d.told.filter { $0.kind == .withheld }.count == 1)
    }

    @Test func aPictureFromBeforeAnythingWasReadIsHeldBack() {
        let d = Desk(brief, hides: nil)
        d.drew(1000, box(0, 0), hash: 1)
        d.watch.hide(hidden(at: 1005))
        #expect(d.told.map(\.why) == [.outOfDate])
        d.drew(1010, box(0, 0), hash: 1)
        #expect(d.kinds == [.withheld, .changed])
    }

    @Test func fewPicturesWaitAndNoneOfAnotherFilter() {
        let d = Desk(brief, hides: nil), most = eventSettings.regions.maxRegions
        for i in 0...most { d.drew(1000 + Double(i), box(Double(i) * 20, 0), hash: 1) }
        #expect(d.kinds == [.withheld] && d.told[0].change.boxes == [box(0, 0)])
        d.told.removeAll()
        d.drew(1100, box(500, 50), hash: 1, epoch: 2)
        d.ring(at: 1300)
        #expect(d.told.map(\.change.epoch) == [2] && d.told[0].change.boxes == [box(500, 50)])
    }

    // MARK: - the readings

    @Test func anOlderWordIsNotTaken() {
        var h = HiddenPlaces(maxAgeMs: 50)
        #expect(h.known(field) == nil && h.why(field, at: 0) == .outOfDate)
        let taken = [hidden(n: 2, at: 10, [(field, .notKnown)]), hidden(n: 1, at: 20), hidden(n: 3, at: 9), hidden(n: 2, at: 9),
                     hidden(n: 2, at: 100)].map { h.took($0) }
        #expect(taken == [true, false, false, false, true])
        #expect(h.why(field, at: ms(100)) == .notKnown)                        // the same number: the same places
        #expect(h.why(field, at: ms(10)) == .notKnown && h.why(box(0, 0), at: ms(10)) == nil)
        #expect(h.why(box(0, 0), at: ms(9)) == .outOfDate)
        #expect(h.why(box(0, 0), at: ms(150)) == nil && h.why(box(0, 0), at: ms(150) + 1) == .outOfDate)
    }

    @Test func aPictureBetweenTwoReadingsIsJudgedByBoth() {
        var h = HiddenPlaces(maxAgeMs: 50)
        let other = box(300, 0)
        _ = h.took(hidden(n: 1, at: 10, [(field, .passwordField)])); _ = h.took(hidden(n: 2, at: 20, [(other, .protectedApp)]))
        #expect(h.why(field, at: ms(15)) == .passwordField && h.why(other, at: ms(15)) == .protectedApp)
        #expect(h.why(field, at: ms(20)) == nil && h.why(other, at: ms(20)) == .protectedApp)
        #expect(h.why(box(0, 0), at: ms(10)) == nil && h.why(box(0, 0), at: ms(9)) == .outOfDate)
    }

    @Test func theRequestIsReadStrictly() throws {
        let set = try HiddenSet(wire())
        #expect(set == HiddenSet(number: 3, readNs: 5, secureInput: false,
                                 places: [.init(box: Box(x: 1, y: 2, width: 3, height: 4.5), why: .passwordField)]))
        func place(_ box: Any, _ why: String) -> [String: Any?] { ["places": [["box": box, "why": why] as [String: Any]]] }
        let wrong: [([String: Any?], String)] = [
            (["number": 0], "number"), (["number": nil], "number"), (["read_ns": -1], "read_ns"), (["read_ns": 1.5], "read_ns"),
            (["secure_input": 0], "secure_input"), (["places": nil], "places"), (["places": [1]], "places"),
            (place([1, 2, 3], "not_known"), "places.box"), (place([1, 2, 3, true], "not_known"), "places.box"),
            (place([1, 2, 3, Double.infinity], "not_known"), "places.box"), (place([1, 2, 3, 4], "My Bank"), "places.why")]
        for (over, field) in wrong { #expect(throws: FieldRefused(field)) { try HiddenSet(wire(over)) } }
    }

    @Test func aNewerWordOfAnotherReasonDoesNotReplaceIt() {
        let there = WindowChange(epoch: 1, shownNs: 1, boxes: [box(0, 0)])
        let one = ScreenDelta(.withheld, there, why: .notKnown)
        #expect(one.isCovered(by: one) && !one.isCovered(by: ScreenDelta(.withheld, there, why: .passwordField)))
    }
}
