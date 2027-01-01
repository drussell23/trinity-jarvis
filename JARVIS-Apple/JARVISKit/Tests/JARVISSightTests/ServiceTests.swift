//  The service between the kernel, the source and the lifecycle, with a source
//  that captures nothing and a clock that moves when it is told to.

import Foundation
import Testing
@testable import JARVISSight

private final class FakeSource: CaptureSource, @unchecked Sendable {
    var calls: [String] = []
    var plan: CapturePlan?
    var running: [RunningApplication]? = [RunningApplication(bundle: "com.a", pid: 5)]
    var report: (@Sendable (SourceReport) -> Void)?
    func open(_ plan: CapturePlan, report: @escaping @Sendable (SourceReport) -> Void) {
        calls.append("open"); self.plan = plan; self.report = report
    }
    func applications(_ told: @escaping @Sendable ([RunningApplication]?) -> Void) { calls.append("list"); told(running) }
    func start(_ scope: CaptureScope) { calls.append("start " + scope.applications.sorted().joined(separator: ",")) }
    func rescope(_ scope: CaptureScope) { calls.append("rescope " + scope.applications.sorted().joined(separator: ",")) }
    func rate(_ framesPerSecond: Int, _ told: @escaping @Sendable (Bool) -> Void) { told(framesPerSecond < 100) }
    func quarantine() { calls.append("quarantine") }
    func seed(_ epoch: UInt64) { calls.append("seed \(epoch)") }
    func takeNow() { calls.append("take now") }
    func hide(_ set: HiddenSet) { calls.append("hide \(set.number)") }
    func stop() { calls.append("stop") }
}

private final class Bench: @unchecked Sendable {
    let queue = DispatchQueue(label: "sight.test")
    var sources: [FakeSource] = []
    var said: [[String: Any]] = []
    var clear = true
    var timers: [(ms: Double, work: @Sendable () -> Void)] = []
    var streams: SightStreams!

    init(limit: Int = 2) {
        streams = SightStreams(queue: queue, limit: limit,
                               source: { [unowned self] in sources.append(FakeSource()); return sources.last! },
                               after: { [unowned self] ms, work in timers.append((ms, work)) },
                               line: Line(isClear: { [unowned self] in clear }, nowNs: { 77 }),
                               emit: { [unowned self] in said.append($0) })
    }

    var source: FakeSource { sources.last! }
    func ask(_ type: String, _ body: [String: Any] = [:], id: String = "m") {
        queue.sync { streams.handle(type, body.merging(["id": id]) { given, _ in given }) }
        settle()
    }
    func report(_ r: SourceReport) { source.report?(r); settle() }
    func ring(_ i: Int) { timers[i].work(); settle() }
    func settle() { queue.sync {} }
    var states: [String] { said.compactMap { $0["state"] as? String } }
    var refusals: [String] { said.compactMap { $0["why"] as? String } }
    func started() { ask("open", plan()); ask("start", under(["com.Apple.Finder", "a"], except: [9])) }
    func live() { started(); report(.applied(1)); report(.frame(1)) }
}

private func scope(_ apps: [String], except: [Int] = [], change: Int = 1) -> [String: Any] {
    ["scope": ["applications": apps, "except_windows": except] as [String: Any], "change": change]
}

private func under(_ apps: [String], except: [Int] = []) -> [String: Any] {
    scope(apps, except: except).merging(
        ["limits": ["seed_frame_timeout_ms": 900, "post_filter_seed_delay_ms": 120]]) { a, _ in a }
}

private func plan() -> [String: Any] {
    ["ring": "/r", "window": 0, "display": 7, "fps": 60, "skip_idle_frames": true, "list_timeout_ms": 300, "change_timeout_ms": 500,
     "events": given]
}

@Suite struct ServiceTests {
    @Test func aStartIsPassedOnAndEachStateIsSaidOnce() {
        let b = Bench(); b.live()
        b.report(.frame(1))
        #expect(b.states == ["EXT_READY", "STREAM_APPLYING", "STREAMING_SEEKING_SEED", "STREAMING_LIVE"])
        #expect(b.said.last?["stream"] as? UInt64 == 1 && b.said.last?["epoch"] as? UInt64 == 1)
        #expect(b.said.allSatisfy { $0["id"] as? String == "m" })
        #expect(b.source.plan == CapturePlan(ring: "/r", window: 0, display: 7, framesPerSecond: 60, skipIdleFrames: true,
                                             listTimeoutMs: 300, changeTimeoutMs: 500, events: eventSettings))
        #expect(b.source.calls == ["open", "start a,com.apple.finder"])
    }

    private func drew(_ at: Double, epoch: UInt64 = 1) -> SourceReport {
        .drew(ScreenDelta(.changed, WindowChange(epoch: epoch, shownNs: ms(at), boxes: [box(at, 0)])))
    }

    @Test func aChangeIsToldOnlyOfALiveStreamAndItsOwnFilter() {
        let b = Bench(); b.started()
        func changes() -> [[String: Any]] { b.said.filter { $0["type"] as? String == "changes" } }
        b.report(drew(1)); b.report(.applied(1)); b.report(drew(2))
        #expect(changes().isEmpty)
        b.report(.frame(1)); b.report(drew(3)); b.report(drew(4, epoch: 2))
        #expect(changes().count == 1 && changes()[0]["id"] as? String == "m" && changes()[0]["emitted_ns"] as? UInt64 == 77)
        #expect((changes()[0]["events"] as? [[String: Any]])?.first?["display_time_ns"] as? UInt64 == ms(3))
        b.ask("quarantine"); b.report(drew(5))
        #expect(changes().count == 1)
    }

    @Test func aSlowReaderIsToldLaterAndNothingOfAFilterThatIsOver() {
        let b = Bench(); b.live()
        func events() -> [Int] { b.said.compactMap { ($0["events"] as? [Any])?.count } }
        b.clear = false
        b.report(drew(20)); b.report(drew(40))
        b.queue.sync { b.streams.drained() }
        #expect(events() == [])
        b.clear = true
        b.queue.sync { b.streams.drained(); b.streams.drained() }
        #expect(events() == [2])
        b.clear = false
        b.report(drew(60)); b.ask("scope", scope(["a"])); b.report(.applied(2)); b.report(.frame(2))
        b.clear = true
        b.queue.sync { b.streams.drained() }
        #expect(events() == [2])
    }

    @Test func aStreamThatAskedForNoChangesIsToldNoneAndTheAskingIsRequired() {
        let b = Bench()
        b.ask("open", plan().merging(["events": NSNull()]) { $1 })
        b.ask("start", under(["a"])); b.report(.applied(1)); b.report(.frame(1)); b.report(drew(1))
        #expect(b.states.last == "STREAMING_LIVE" && !b.said.contains { $0["type"] as? String == "changes" })
        var none = plan(); none["events"] = nil
        b.ask("open", none, id: "n")
        var wrong = given; wrong["burst"]!["max_ms"] = nil
        b.ask("open", plan().merging(["events": wrong]) { $1 }, id: "n")
        #expect(b.refusals == ["events is missing or unusable", "events.burst.max_ms is missing or unusable"])
    }

    @Test func aStillScreenIsSeededAfterTheDelayThenGivenUp() {
        let b = Bench(); b.started(); b.report(.applied(1))
        #expect(b.timers.map(\.ms) == [120, 900])
        b.ring(0)
        #expect(b.source.calls.last == "seed 1")
        b.ring(1)
        #expect(b.source.calls.last == "stop")
        #expect(b.said.last?["state"] as? String == "FAILED" && b.said.last?["reason"] as? String == "STILL_SCREEN_NO_SEED")
    }

    @Test func aStartThatFailsSaysWhyAndIsTriedAgainAsAnotherStream() {
        let b = Bench(); b.started(); b.report(.failed(.permissionMissing))
        #expect(b.said.last?["reason"] as? String == "TCC_PERMISSION_MISSING")
        b.ask("start", under(["a"])); b.ask("open", plan())
        #expect(b.refusals == ["already started", "already open"])
        b.ask("stop"); b.started(); b.report(.applied(1))
        #expect(b.said.last?["stream"] as? UInt64 == 2)
    }

    @Test func whatIsHiddenReachesTheSourceAndANewReadingIsAskedOfTheKernel() {
        let b = Bench(); b.started()
        b.ask("hidden", ["number": 3, "read_ns": 5, "secure_input": false, "places": [] as [Any]])
        #expect(b.source.calls.last == "hide 3" && b.refusals.isEmpty)
        b.report(.hiddenDue)
        #expect(b.said.last?["type"] as? String == "hidden_due" && b.said.last?["id"] as? String == "m")
        b.ask("hidden", ["number": 3])
        #expect(b.refusals == ["places is missing or unusable"] && b.source.calls.last == "hide 3")
    }

    @Test func aStreamThatTellsNoChangesHasNothingToHide() {
        let b = Bench()
        b.ask("open", plan().merging(["events": NSNull()]) { $1 })
        b.ask("hidden", ["number": 3, "read_ns": 5, "secure_input": false, "places": [] as [Any]])
        #expect(b.refusals == ["changes of the screen are not told"] && !b.source.calls.contains("hide 3"))
    }

    @Test func aPictureOnRequestIsTakenOnlyWhileLive() {
        let b = Bench(); b.started(); b.ask("take_now")
        #expect(b.refusals == ["the stream is not live"] && !b.source.calls.contains("take now"))
        b.report(.applied(1)); b.report(.frame(1)); b.ask("take_now")
        #expect(b.source.calls.last == "take now")
        b.ask("quarantine"); b.ask("take_now")
        #expect(b.source.calls.last == "quarantine" && b.refusals.count == 2)
    }

    @Test func aScopeThatHidesSeedsAtOnceAndOneThatOnlyAddsWaits() {
        let b = Bench(); b.live()
        b.ask("scope", scope(["a"], except: [9])); b.report(.applied(2))
        #expect(b.source.calls.suffix(2) == ["rescope a", "seed 2"])
        b.report(.frame(2))
        b.ask("scope", scope(["a", "b"], except: [9])); b.report(.applied(3))
        #expect(b.source.calls.last == "rescope a,b")
        b.report(.frame(3))
        b.ask("scope", scope(["a", "b"], except: [9, 10])); b.report(.applied(4))
        #expect(b.source.calls.last == "seed 4")
    }

    @Test(arguments: [true, false]) func theNewestScopeWinsAndNothingIsKeptMeanwhile(firstOneFails: Bool) {
        let b = Bench(); b.live()
        for apps in [["x"], ["y"], ["z"]] { b.ask("scope", scope(apps)) }
        #expect(b.source.calls.suffix(3) == ["rescope x", "quarantine", "quarantine"])
        b.report(firstOneFails ? .failed(.streamError) : .applied(2))
        #expect(b.source.calls.last == "rescope z" && b.states.last == "STREAM_APPLYING")
        b.report(.applied(5)); b.report(.frame(5))
        #expect(b.states.last == "STREAMING_LIVE")
        b.ask("scope", scope(["w"])); b.report(.failed(.streamError))
        #expect(b.states.last == "FAILED")                      // nothing waits any more: this one counts
    }

    @Test func theWholeDesktopHidesNothingAndLeavingItDoes() {
        func scope(_ names: Set<String>, _ except: Set<UInt32> = []) -> CaptureScope {
            CaptureScope(applications: names, exceptWindows: except)
        }
        let whole = scope([CaptureScope.everything])
        #expect(!whole.hides(from: scope(["a"])) && !whole.hides(from: whole))
        #expect(scope(["a"]).hides(from: whole))
        #expect(scope([CaptureScope.everything], [7]).hides(from: whole))
    }

    /// The word about change 2 may still be on its way when change 3 is asked for.
    @Test func eachStateNamesTheChangeConfirmedLast() {
        let b = Bench(); b.live()
        func change() -> UInt64? { b.said.last?["change"] as? UInt64 }
        #expect(change() == 1)
        b.ask("scope", scope(["x"], change: 2))
        #expect(change() == 1 && b.states.last == "STREAM_APPLYING")
        b.ask("scope", scope(["y"], change: 3)); b.report(.applied(2))
        #expect(b.states.last == "STREAM_APPLYING")             // 2 was confirmed and is not said to run
        b.report(.applied(3))
        #expect(change() == 3 && b.states.last == "STREAMING_SEEKING_SEED")
        b.ask("scope", scope(["z"], change: 0)); #expect(b.refusals.last?.contains("change") == true)
    }

    @Test func aScopeThatComesDuringTheStartIsAppliedAfterIt() {
        let b = Bench(); b.started(); b.ask("scope", scope(["a"]))
        b.report(.applied(1))
        #expect(b.source.calls.suffix(2) == ["quarantine", "rescope a"])
        b.report(.applied(3))
        #expect(b.states.last == "STREAMING_SEEKING_SEED")
    }

    @Test func aFailedStartIsNotSavedByWhatCameAfterIt() {
        for later in ["scope", "quarantine"] {
            let b = Bench(); b.started(); b.ask(later, scope(["a"])); b.report(.failed(.permissionMissing))
            #expect(b.states.last == "FAILED" && b.source.calls.last == "stop")
        }
    }

    /// Held: not live, nothing kept, until a scope asked for after it is confirmed.
    @Test func aQuarantineHoldsUntilALaterScope() {
        let b = Bench(); b.live()
        b.ask("quarantine")
        #expect(b.source.calls.last == "quarantine" && b.states.last == "STREAM_APPLYING")
        b.report(.frame(1))
        #expect(b.states.last == "STREAM_APPLYING")
        b.ask("scope", scope(["a"]))
        #expect(b.source.calls.last == "rescope a")
        b.report(.applied(3)); b.report(.frame(3))
        #expect(b.states.last == "STREAMING_LIVE")
    }

    @Test(arguments: [true, false]) func aQuarantineOutlivesTheChangeItOvertook(itFails: Bool) {
        let b = Bench(); b.live()
        b.ask("scope", scope(["x"])); b.ask("scope", scope(["y"])); b.ask("quarantine")
        b.report(itFails ? .failed(.streamError) : .applied(2)); b.report(.frame(2))
        #expect(b.states.last == "STREAM_APPLYING" && b.source.calls.last == "quarantine")   // y came before it
        b.ask("scope", scope(["z"])); b.report(.applied(4)); b.report(.frame(4))
        #expect(b.states.last == "STREAMING_LIVE" && b.source.calls.contains("rescope z"))
    }

    @Test func aFailedChangeNobodyReplacedStopsTheStream() {
        let b = Bench(); b.live(); b.ask("scope", scope(["a"])); b.report(.failed(.streamError))
        #expect(b.said.last?["reason"] as? String == "SCK_STREAM_ERROR" && b.source.calls.last == "stop")
    }

    @Test func whatRunsAndTheRateAreAnswered() {
        let b = Bench(); b.ask("open", plan()); b.ask("applications")
        let listed = b.said.last?["applications"] as? [[Any]]
        #expect(listed?.count == 1 && listed?[0][0] as? String == "com.a" && listed?[0][1] as? Int == 5)
        b.source.running = nil; b.ask("applications")
        #expect(b.said.last?["type"] as? String == "applications" && b.said.last?["applications"] is NSNull)
        b.ask("rate", ["fps": 30]); #expect(b.said.last?["taken"] as? Bool == true)
        b.ask("rate", ["fps": 200]); #expect(b.said.last?["taken"] as? Bool == false && b.said.last?["fps"] as? Int == 200)
        b.ask("rate", ["fps": 0]); #expect(b.refusals.count == 1)
    }

    @Test func nobodyAttachedNothingCaptured() {
        let b = Bench(); b.live(); b.ask("open", plan(), id: "w")
        b.queue.sync { b.streams.endAll() }
        #expect(b.sources.allSatisfy { $0.calls.last == "stop" })   // the one never started is let go too
        b.ask("open", plan())
        #expect(b.refusals.isEmpty)
    }

    @Test func streamsAreApartAndNoMoreThanTheLimit() {
        let b = Bench(); b.live(); b.ask("open", plan(), id: "w"); b.ask("open", plan(), id: "x")
        #expect(b.sources.count == 2 && b.refusals == ["2 streams are open: no more"])
        b.sources[0].report?(.failed(.streamError)); b.settle()
        #expect(b.said.last?["id"] as? String == "m" && b.sources[1].calls == ["open"])
        b.ask("stop", id: "w")
        #expect(b.sources[1].calls == ["open", "stop"])             // never started, and still let go
        #expect(b.said.last?["type"] as? String == "stopped" && b.said.last?["id"] as? String == "w")
        b.ask("open", plan(), id: "x")
        #expect(b.sources.count == 3)
    }

    @Test func whatAStoppedStreamStillSaysIsNobodys() {
        let b = Bench(); b.started(); let old = b.source.report
        b.ask("stop"); b.started()
        old?(.applied(1)); old?(.failed(.streamError)); b.settle()
        #expect(b.states.last == "STREAM_APPLYING")
    }

    @Test func aRequestMissingAnythingIsNamedAndOpensNothing() {
        for key in plan().keys {
            let b = Bench(); var body = plan(); body[key] = nil
            b.ask("open", body)
            #expect(b.refusals.count == 1 && b.refusals[0].contains(key) && b.sources.isEmpty)
        }
        let wrong: [(String, Any)] = [("fps", 0), ("fps", 1.5), ("fps", true), ("skip_idle_frames", 1), ("display", -1),
                                      ("window", -1), ("ring", ""), ("change_timeout_ms", 0), ("list_timeout_ms", 0)]
        for (key, value) in wrong {
            let b = Bench(); var body = plan(); body[key] = value
            b.ask("open", body)
            #expect(b.refusals.count == 1 && b.sources.isEmpty, "\(key)=\(value)")
        }
    }

    @Test func aStartMissingAnythingIsNamedAndStartsNothing() {
        let bad: [[String: Any]] = [scope(["a"]), ["limits": ["seed_frame_timeout_ms": 900, "post_filter_seed_delay_ms": 1]],
                                    under([""]), under(["a"], except: [0]),
                                    under(["a"]).merging(["scope": ["applications": ["a"]]]) { _, new in new }]
        for body in bad {
            let b = Bench(); b.ask("open", plan()); b.ask("start", body)
            #expect(b.refusals.count == 1 && b.source.calls == ["open"])
        }
    }

    @Test func otherRequests() {
        let b = Bench()
        b.queue.sync { b.streams.attached() }; #expect(b.said.last?["type"] as? String == "ready" && b.said.last?["streams"] as? Int == 2)
        b.ask("ping", ["t": 5]); #expect(b.said.last?["type"] as? String == "pong" && b.said.last?["t"] as? Int == 5)
        b.ask("status"); b.ask("stop", ["id": 4]); b.ask("open", plan())
        b.ask("scope", scope(["a"])); b.ask("quarantine"); b.ask("nonsense")
        #expect(b.refusals == ["no such stream", "id is missing or unusable", "no stream runs", "no stream runs", "unknown request"])
        #expect(b.source.calls == ["open"])
        b.ask("status"); #expect(b.said.last?["state"] as? String == "EXT_READY")
    }
}
