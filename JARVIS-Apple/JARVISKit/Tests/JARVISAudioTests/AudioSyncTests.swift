import CryptoKit
import Foundation
import Testing
@testable import JARVISAudio
import JARVISLink

/// Restarting both microphone clients (`AudioSync.swift`): the judgements, with no audio.
extension OneAtATime {
struct AudioSyncTests {
    static let settings: AudioSyncSettings = {
        var s = AudioSyncSettings()
        s.confirmTurns = 2; s.clearedTolMs = 10; s.turnWaitBaseMs = 500; s.turnWaitMarginMs = 150; s.turnWaitHardCapMs = 2000
        return s
    }()
    static let clock = DeliveryClock(deliveries: 1, frames: 480, ageMs: 13, oldestMs: 13, queuedFrames: 480, missingFrames: 0)
    static func report(_ lag: Double, turn: UInt64, baseline: Double? = -20.7, fault: Bool) -> TapAlignmentReport {
        TapAlignmentReport(route: "r", alignmentMs: lag, baselineMs: baseline, residualMs: 1, psr: 99, priorMs: 0,
                           raw: clock, processed: clock, turn: turn,
                           fault: fault ? RawFeedFault(reason: .drifted, lagMs: lag, baselineMs: baseline, limitMs: 120) : nil)
    }
    func sync(_ readings: [(Double, UInt64, Bool)], baseline: Double? = -20.7) -> FeedSync {
        var s = FeedSync(settings: Self.settings)
        for (lag, turn, fault) in readings { s.observe(Self.report(lag, turn: turn, baseline: baseline, fault: fault), transportMaxMs: 100) }
        return s
    }
    func restarted(_ s: inout FeedSync) { let begun = s.begin(); #expect(begun); s.rebuilt() }
    func verifying(baseline: Double? = -20.7) -> FeedSync {
        var s = sync([(107.3, 1, true), (555.4, 2, true)], baseline: baseline)
        restarted(&s)
        #expect(s.state == .verifyingReset)
        return s
    }

    // MARK: healthy -> restart_pending

    @Test func aRestartIsPendingOnlyOnceEnoughTurnsInARowAreFaults() {
        #expect(sync([]).state == .healthy)
        #expect(sync([(107.3, 1, true)]).state == .healthy)
        #expect(sync([(107.3, 1, true), (107.3, 2, true)]).state == .restartPending)
        #expect(sync([(107.3, 1, true), (-20.7, 2, false), (107.3, 3, true)]).state == .healthy)
        #expect(sync([(107.3, 1, true), (-20.7, 2, false), (107.3, 3, true), (171.3, 4, true)]).state == .restartPending)
    }

    /// A turn cut wrong is measured at once and again after it: that is one turn.
    @Test func oneTurnMeasuredTwiceCountsOnce() {
        #expect(sync([(107.3, 7, true), (107.3, 7, true), (107.3, 7, true)]).state == .healthy)
    }

    @Test func aTurnThatWasNotFoundSaysNothing() {
        var s = sync([(107.3, 1, true)]), lost = Self.report(107.3, turn: 2, fault: true)
        lost.residualMs = nil
        do { let out = s.observe(lost, transportMaxMs: 100); #expect(out == nil && s.state == .healthy) }
    }

    @Test func aFeedThatComesBackByItselfIsNotRestarted() {
        var s = sync([(107.3, 1, true), (107.3, 2, true)])
        do { let out = s.observe(Self.report(-20.7, turn: 3, fault: false), transportMaxMs: 100); #expect(out == nil) }
        let begun = s.begin()
        #expect(s.state == .healthy && !begun && s.expectedMs.isEmpty)
    }

    /// The delay goes on growing while the restart waits for a quiet moment.
    @Test func whatIsLookedForIsTheLatestDelayAndTheStart() {
        var s = sync([(107.3, 1, true), (107.3, 2, true), (555.4, 3, true)])
        #expect(s.state == .restartPending && s.expectedMs.isEmpty)                    // the old feed is still measured
        restarted(&s)
        #expect(s.expectedMs == [-20.7, 555.4])
    }

    // MARK: restarting_both -> verifying_reset

    @Test func onlyAPendingRestartBeginsAndOnlyABegunOneIsRebuilt() {
        var s = FeedSync(settings: Self.settings)
        var begun = s.begin(); #expect(!begun && s.state == .healthy)
        s.rebuilt(); #expect(s.state == .healthy)
        s = sync([(107.3, 1, true), (107.3, 2, true)])
        begun = s.begin(); let twice = s.begin(); #expect(begun && s.state == .restartingBoth && !twice)
        do { let out = s.observe(Self.report(107.3, turn: 9, fault: true), transportMaxMs: 100); #expect(out == nil && s.state == .restartingBoth) }
        s.rebuilt(); begun = s.begin(); #expect(s.state == .verifyingReset && !begun)
    }

    // MARK: verifying_reset -> healthy | adaptive_track_only

    @Test(arguments: [(-20.7, true), (-30.7, true), (-10.7, true), (-30.8, false), (-10.6, false), (43.3, false), (555.4, false)])
    func theFirstTurnSaysWhetherTheRestartClearedIt(_ lag: Double, _ cleared: Bool) {
        var s = verifying()
        let said = s.observe(Self.report(lag, turn: 3, fault: lag > 100), transportMaxMs: 100)
        #expect(said == (cleared ? .cleared(beforeMs: 555.4) : .persisted(beforeMs: 555.4)))
        #expect(s.state == (cleared ? .healthy : .adaptiveTrackOnly) && s.expectedMs.isEmpty)
    }

    /// A feed out of bounds from its first reading had no start to go back to.
    @Test func withoutAStartAClearedFeedIsOneWithinItsTransport() {
        var s = verifying(baseline: nil)
        #expect(s.expectedMs == [555.4])
        do { let out = s.observe(Self.report(-100, turn: 3, baseline: nil, fault: false), transportMaxMs: 100); #expect(out == .cleared(beforeMs: 555.4)) }
        s = verifying(baseline: nil)
        do { let out = s.observe(Self.report(100.1, turn: 3, baseline: nil, fault: true), transportMaxMs: 100); #expect(out == .persisted(beforeMs: 555.4)) }
    }

    @Test func aFeedFarAheadIsNotClearedEither() {
        var s = verifying(baseline: nil)
        let said = s.observe(Self.report(-3_000, turn: 3, baseline: nil, fault: true), transportMaxMs: 100)
        #expect(said == .persisted(beforeMs: 555.4))
    }

    /// Not once more, whatever it does, on this route.
    @Test func aPersistingDelayIsOnlyFollowed() {
        var s = verifying()
        s.observe(Self.report(555.4, turn: 3, fault: true), transportMaxMs: 100)
        for turn in UInt64(4)...20 { #expect(s.observe(Self.report(3_000, turn: turn, fault: true), transportMaxMs: 100) == nil) }
        let begun = s.begin(); #expect(s.state == .adaptiveTrackOnly && !begun)
    }

    @Test func aClearedFeedThatSlipsAgainIsConfirmedAgainFirst() {
        var s = verifying()
        s.observe(Self.report(-20.7, turn: 3, fault: false), transportMaxMs: 100)
        s.observe(Self.report(107.3, turn: 4, fault: true), transportMaxMs: 100)
        #expect(s.state == .healthy)
        s.observe(Self.report(107.3, turn: 5, fault: true), transportMaxMs: 100)
        #expect(s.state == .restartPending)
    }

    @Test func anotherRouteStartsAfreshAndTheSameOneDoesNot() {
        var s = verifying()
        s.observe(Self.report(555.4, turn: 3, fault: true), transportMaxMs: 100)
        s.attached(route: "built-in"); #expect(s.state == .healthy)                  // the first route it is told of
        s = sync([]); s.attached(route: "built-in")
        for t in UInt64(1)...2 { s.observe(Self.report(107.3, turn: t, fault: true), transportMaxMs: 100) }
        restarted(&s)
        s.attached(route: "built-in"); #expect(s.state == .verifyingReset)
        s.attached(route: "airpods"); #expect(s.state == .healthy && s.expectedMs.isEmpty)
    }

    // MARK: the quiet gate

    /// All of it, or nothing: each alone holds the restart back.
    @Test func everyConditionAloneHoldsTheRestartBack() {
        let quiet = QuietMoment(heardAgoS: 5, line: false, queued: false, onset: false, floor: false)
        #expect(quiet.blockedBy(minQuietS: 5) == nil)
        func with(_ change: (inout QuietMoment) -> Void) -> String? { var q = quiet; change(&q); return q.blockedBy(minQuietS: 5) }
        #expect(with { $0.heardAgoS = 4.999 } == "heard_lately")
        #expect(with { $0.heardAgoS = nil } == "turn_in_flight")
        #expect(with { $0.line = true } == "speaking" && with { $0.queued = true } == "speaking")
        #expect(with { $0.onset = true } == "onset_undecided")
        #expect(with { $0.floor = true } == "user_holds_floor")
    }

    // MARK: the wait

    @Test(arguments: [(-20.7, 650.0), (0, 650), (43.3, 693.3), (555.4, 1_205.4), (1_350, 2_000), (3_051, 2_000)])
    func aTurnWaitsForTheDelayInForceAndNeverPastTheCap(_ lag: Double, _ wait: Double) {
        #expect(abs(Self.settings.turnWaitMs(delayMs: lag) - wait) < 1e-9)
    }

    @Test func thePolicysNumbersAreReadAndABadOneIsRefused() {
        let c = AudioDaemonConfig.load(environment: ["HOME": "/tmp", "JARVIS_AUDIOD_SYNC_CONFIRM_TURNS": "3",
            "JARVIS_AUDIOD_SYNC_RESTART_BOTH_THRESHOLD_MS": "150", "JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS": "0"])
        #expect(c.audioSync.confirmTurns == 3 && c.audioSync.restartBothThresholdMs == 150)
        #expect(c.audioSync.teardownSettleMs == AudioSyncSettings().teardownSettleMs)
        #expect(c.rejected == ["JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS=0"])
    }

    // MARK: the evidence

    static func at(_ s: Double) -> UInt64 { HostClock.ticks(ofSeconds: 50_000 + s) }

    @Test func aStepIsReportedWithWhatWasNotedSinceTheTurnBefore() throws {
        var e = AudioEvidence(stepMs: 40, limit: 8)
        e.note("graph_built", at: Self.at(0))
        do { let s = e.measured(-20.7, at: Self.at(1)); #expect(s == nil) }                          // the first reading moved from nothing
        e.note("overload", "input", at: Self.at(2))
        do { let s = e.measured(19.2, at: Self.at(3)); #expect(s == nil) }                           // 39.9 ms: under the step
        e.note("echo_arrival", numbers: ["raw_ms": 91.5], at: Self.at(5))
        let step = e.measured(83.2, at: Self.at(7)), s = try #require(step)
        #expect(s.fromMs == 19.2 && s.toMs == 83.2 && abs(s.sinceMs - 4_000) < 0.01)
        #expect(s.events.map(\.kind) == ["echo_arrival"] && abs(s.events[0].agoMs - 2_000) < 0.01)
        #expect(s.events[0].numbers == ["raw_ms": 91.5] && s.events[0].detail == "")
    }

    @Test func aStepEitherWayOfExactlyTheBarCounts() {
        var e = AudioEvidence(stepMs: 40, limit: 8)
        _ = e.measured(100, at: Self.at(1))
        let down = e.measured(60, at: Self.at(2)), up = e.measured(100, at: Self.at(3))
        #expect(down != nil && up != nil)
    }

    @Test func aNewFeedHasNotMovedFromTheOldOne() {
        var e = AudioEvidence(stepMs: 40, limit: 8)
        _ = e.measured(555, at: Self.at(1))
        e.newFeed()
        let first = e.measured(-20, at: Self.at(2)), second = e.measured(44, at: Self.at(3))
        #expect(first == nil && second != nil)
    }

    @Test func onlyTheLatestAreKept() {
        var e = AudioEvidence(stepMs: 40, limit: 3)
        _ = e.measured(0, at: Self.at(0))
        for k in 1...9 { e.note("overload", "\(k)", at: Self.at(Double(k))) }
        let s = e.measured(64, at: Self.at(10))
        #expect(s?.events.map(\.detail) == ["7", "8", "9"])
    }

    // MARK: the daemon, in the offline room

    private func daemon(_ more: [String: String] = [:], voice: StandInVoice = StandInVoice(.speak)) async throws -> AudioDaemon {
        let dir = URL(fileURLWithPath: "/tmp/jas-\(UUID().uuidString.prefix(8))", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        // No heartbeat of its own: each test says when the restart is looked at.
        let env = ["JARVIS_AUDIOD_RUNTIME_DIR": dir.path, "JARVIS_AUDIOD_HEARTBEAT_MS": "3600000", "JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS": "60",
                   "JARVIS_AUDIOD_SYNC_MIN_QUIET_BEFORE_RESTART_S": "0.2"].merging(more) { $1 }
        let d = await AudioDaemon(config: AudioDaemonConfig.load(environment: env), mode: .offline, models: .stubs(),
                                  key: SymmetricKey(size: .bits256), voice: voice)
        try await d.start()
        return d
    }

    private func end(_ d: AudioDaemon) async {
        let dir = await d.config.runtimeDirectory
        await d.shutdown(reason: "test over")
        try? FileManager.default.removeItem(at: dir)
    }

    private func until(_ seconds: Double = 5, _ isTrue: () async -> Bool) async -> Bool {
        for _ in 0..<Int(seconds * 100) {
            if await isTrue() { return true }
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        return await isTrue()
    }

    /// What a test asks of the daemon, in one visit.
    struct Look { var state: FeedSync.State, graphs: Int, room: OfflineGraph?, restart: RestartReport? }
    private func look(_ d: AudioDaemon) async -> Look {
        Look(state: await d.sync.state, graphs: await d.graphsBuilt, room: await d.offline, restart: await d.lastRestart)
    }
    private func rebuilt(_ d: AudioDaemon) async -> Bool { let l = await look(d); return l.state == .verifyingReset && l.room != nil }

    private func drift(_ d: AudioDaemon) async {
        for t in UInt64(1)...2 { await d.measured(Self.report(107.3, turn: t, fault: true)) }
    }

    /// Nobody attached, nobody speaking: both clients go, the device is left
    /// alone for the settle time, and new ones come.
    @Test(.timeLimit(.minutes(1))) func bothFeedsAreRebuiltInAQuietMoment() async throws {
        let d = try await daemon()
        weak var old = await look(d).room
        await drift(d)
        #expect(await d.sync.state == .restartPending)
        #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil })
        let began = HostClock.now
        await d.considerRestart()
        #expect(await until { await rebuilt(d) })
        let (route, expected) = (await d.sync.route, await d.ears?.expectedMs)
        #expect(route != nil && expected == [-20.7, 107.3])
        #expect(HostClock.seconds(from: began, to: HostClock.now) >= 0.06)
        #expect(await until { await d.lastRestart != nil })
        let now = await look(d)
        #expect(old == nil && now.graphs == 2)
        #expect(now.restart?.enginesReleased == true)
        #expect(now.restart?.microphoneStillOpen == nil)
        let heard = now.room?.processed.ring.framesWritten ?? .max
        #expect(await until { (now.room?.processed.ring.framesWritten ?? 0) > heard })       // it hears again
        #expect(await d.measured(Self.report(-20.7, turn: 9, fault: false)) == .cleared(beforeMs: 107.3))
        await end(d)
    }

    @Test(.timeLimit(.minutes(1))) func nothingIsRestartedWhileTheRoomIsNotQuiet() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_SYNC_MIN_QUIET_BEFORE_RESTART_S": "3600"])
        await drift(d)
        for _ in 0..<5 { await d.considerRestart() }
        let l = await look(d); #expect(l.state == .restartPending && l.restart == nil)
        await end(d)
    }

    /// The old graph's last word arrives while the new one is not there yet.
    @Test(.timeLimit(.minutes(1))) func anInterruptionDuringARestartDoesNotBuildAGraphOfItsOwn() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS": "400"])
        await drift(d)
        #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil })
        await d.considerRestart()
        #expect(await until { let l = await look(d); return l.state == .restartingBoth && l.room == nil })
        await d.powerEvent("wake")
        #expect(await d.graphsBuilt == 1)
        #expect(await until { await rebuilt(d) })
        try await Task.sleep(nanoseconds: 300_000_000)
        #expect(await d.graphsBuilt == 2)
        await end(d)
    }

    /// Ended in the middle of a restart: no microphone is opened afterwards.
    @Test(.timeLimit(.minutes(1))) func aDaemonStoppedDuringARestartStaysStopped() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS": "300"])
        await drift(d)
        #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil })
        await d.considerRestart()
        #expect(await until { await d.sync.state == .restartingBoth })
        await end(d)
        try await Task.sleep(nanoseconds: 500_000_000)
        let l = await look(d); #expect(l.graphs == 1 && l.room == nil)
    }

    /// With a backend there, its word is asked for, and only a yes to the last question counts.
    @Test(.timeLimit(.minutes(1))) func anAttachedBackendDecides() async throws {
        let d = try await daemon()
        await drift(d)
        #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil })
        let first = try #require(await d.askRestart()), ask = try #require(await d.askRestart())
        #expect(first != ask)
        await d.restartAnswered(askId: first, quiet: true)
        await d.restartAnswered(askId: ask, quiet: false)
        await d.restartAnswered(askId: ask, quiet: true)                                     // answered already
        #expect(await d.sync.state == .restartPending)
        let again = try #require(await d.askRestart())
        await d.restartAnswered(askId: again, quiet: true)
        #expect(await until { await d.sync.state == .verifyingReset })
        await end(d)
    }

    /// Past the breaker's bounds the restart waits, and nothing is asked meanwhile.
    @Test(.timeLimit(.minutes(1))) func theBreakerBoundsRestartsOfBothFeedsToo() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_RAW_FEED_RESTART_MAX_PER_WINDOW": "1"])
        for round in UInt64(0)...1 {
            for t in UInt64(1)...2 { await d.measured(Self.report(107.3, turn: round * 10 + t, fault: true)) }
            #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil })
            await d.considerRestart()
            if round == 0 {
                #expect(await until { await rebuilt(d) })
                await d.measured(Self.report(-20.7, turn: 5, fault: false))
            }
        }
        try await Task.sleep(nanoseconds: 200_000_000)
        let l = await look(d); #expect(l.state == .restartPending && l.graphs == 2)
        #expect(await d.askRestart() == nil)
        await end(d)
    }

    // MARK: what it says, and what it is told

    /// Every event of `type` so far, as `key=value` of the keys asked for.
    private func said(_ d: AudioDaemon, _ type: String, _ keys: String...) async -> [String] { await d.said(type, keys) }
    private func tell(_ d: AudioDaemon, _ json: String) async {
        await d.handle(Wire.Frame(flags: .handshake, seq: 0, jsonData: Data(json.utf8)))
    }
    private func quiet(_ d: AudioDaemon) async { #expect(await until { await d.restartMoment().blockedBy(minQuietS: 0.2) == nil }) }

    @Test(.timeLimit(.minutes(1))) func eachStepOfARestartIsSaid() async throws {
        let d = try await daemon()
        await drift(d)
        await d.measured(Self.report(171.3, turn: 3, fault: true))                            // pending is said once
        await quiet(d)
        await d.considerRestart()
        #expect(await until { await d.lastRestart != nil })
        await d.measured(Self.report(235.3, turn: 4, fault: true))
        #expect(await said(d, "raw_feed", "state", "reason", "lag_ms", "limit_ms", "before_ms", "engines_released") == [
            "restart_pending drifted 107.3 120.0 - -", "restarting_both behind - - - -",
            "verifying restarted_both - - - true", "followed restart_did_not_help 235.3 - 171.3 -"])
        #expect(await d.sync.state == .adaptiveTrackOnly)
        // 64 ms between the turns before; nothing from the old feed to the new one.
        #expect(await said(d, "raw_feed_step", "from_ms", "to_ms") == ["107.3 171.3"])
        await end(d)
    }

    @Test(.timeLimit(.minutes(1))) func aClearedFeedIsSaidAndTheAnswerComesOverTheWire() async throws {
        let d = try await daemon()
        await drift(d)
        await quiet(d)
        let id = try #require(await d.askRestart())
        #expect(await said(d, "audio_restart_ask", "ask_id") == [id])
        await tell(d, #"{"type": "audio_restart_reply", "ask_id": "\#(id)"}"#)
        #expect(await said(d, "error", "code") == ["bad_audio_restart_reply"])
        await tell(d, #"{"type": "audio_restart_reply", "ask_id": "\#(id)", "quiet": true, "why": ""}"#)
        #expect(await until { await d.lastRestart != nil })
        await d.measured(Self.report(-20.7, turn: 4, fault: false))
        #expect(await said(d, "raw_feed", "state", "before_ms").last == "cleared 107.3")
        await end(d)
    }

    /// Said while the microphone is away, a line is played when it is back.
    @Test(.timeLimit(.minutes(1))) func aLineThatComesDuringARestartIsPlayedAfterIt() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_SYNC_TEARDOWN_SETTLE_MS": "300"])
        await drift(d)
        await quiet(d)
        await d.considerRestart()
        #expect(await until { let l = await look(d); return l.state == .restartingBoth && l.room == nil })
        await tell(d, #"{"type": "speak", "request_id": "r1", "text": "I am back."}"#)
        #expect(await said(d, "speech_dropped", "reason") == [])
        #expect(await until { await said(d, "speech_started", "request_id") == ["r1"] })
        await end(d)
    }

    @Test(.timeLimit(.minutes(1))) func aLineBeingSaidHoldsTheRestartBack() async throws {
        let d = try await daemon()
        await drift(d)
        await quiet(d)
        await tell(d, #"{"type": "speak", "request_id": "r1", "text": "One moment."}"#)
        #expect(await d.restartMoment().blockedBy(minQuietS: 0.2) == "speaking")
        await d.considerRestart()
        #expect(await d.sync.state == .restartPending)
        await end(d)
    }

    @Test(.timeLimit(.minutes(1))) func theHeartbeatLooksAtIt() async throws {
        let d = try await daemon(["JARVIS_AUDIOD_HEARTBEAT_MS": "50"])
        await drift(d)
        #expect(await until { await d.lastRestart != nil })
        await end(d)
    }

    /// Asked for only when one is pending and nothing else has the raw feed.
    @Test(.timeLimit(.minutes(1))) func nothingIsAskedWithoutAPendingRestart() async throws {
        let d = try await daemon()
        await quiet(d)
        #expect(await d.askRestart() == nil)
        await drift(d)
        await d.rawClientRestarting(true)
        #expect(await d.askRestart() == nil)
        await d.rawClientRestarting(false)
        #expect(await d.askRestart() != nil)
        await end(d)
    }

    /// The backend's yes is a moment old: a line has begun since.
    @Test(.timeLimit(.minutes(1))) func aYesIsNotTakenOnceItIsNotQuietAnyMore() async throws {
        let d = try await daemon()
        await drift(d)
        await quiet(d)
        let id = try #require(await d.askRestart())
        await tell(d, #"{"type": "speak", "request_id": "r1", "text": "One moment."}"#)
        await d.restartAnswered(askId: id, quiet: true)
        #expect(await d.sync.state == .restartPending)
        await end(d)
    }

    /// Still being rendered, nothing of it at the speaker yet.
    @Test(.timeLimit(.minutes(1))) func aLineBeingRenderedHoldsTheRestartBack() async throws {
        let d = try await daemon(voice: StandInVoice(.hang))
        await quiet(d)
        let line = Task { await tell(d, #"{"type": "speak", "request_id": "r1", "text": "One moment."}"#) }
        #expect(await until { await d.restartMoment().queued })
        await end(d)
        line.cancel()
    }

    @Test func thePolicyReachesTheJudgementAndALineIsLookedForInBothFeeds() async throws {
        let d = try await daemon()
        await tell(d, #"{"type": "configure", "config": {"JARVIS_AUDIOD_SYNC_CONFIRM_TURNS": "4"}}"#)
        #expect(await d.sync.settings.confirmTurns == 4)
        await tell(d, #"{"type": "speak", "request_id": "r1", "text": "Here."}"#)
        #expect(await until { await d.ears?.echoFrom != nil })
        await end(d)
    }

    @Test func aTurnNotFoundIsNoStep() async throws {
        let d = try await daemon()
        await d.measured(Self.report(-20.7, turn: 1, fault: false))
        var lost = Self.report(300, turn: 2, fault: false)
        lost.residualMs = nil
        await d.measured(lost)
        #expect(await said(d, "raw_feed_step", "to_ms") == [])
        await end(d)
    }

    @Test func aStepsFrameCarriesItsEvents() throws {
        let step = RawFeedStep(fromMs: 1, toMs: 65, sinceMs: 9_000, events: [
            .init(kind: "echo_arrival", detail: "", numbers: ["raw_ms": 91.5], agoMs: 12), .init(kind: "overload", detail: "input", numbers: [:], agoMs: 3)])
        let f = step.frame, events = try #require(f["events"] as? [[String: Any]])
        #expect(f["type"] as? String == "raw_feed_step" && f["from_ms"] as? Double == 1 && f["to_ms"] as? Double == 65 && f["since_ms"] as? Double == 9_000)
        #expect(events[0]["kind"] as? String == "echo_arrival" && events[0]["raw_ms"] as? Double == 91.5 && events[0]["ago_ms"] as? Double == 12)
        #expect(events[1]["detail"] as? String == "input" && events.count == 2)
    }

    @Test func anEchoNotFoundHasNoNumber() {
        #expect(EchoArrival(rawMs: 91.5, rawPsr: 30).numbers == ["raw_ms": 91.5])
        #expect(EchoArrival(processedMs: 7).numbers == ["processed_ms": 7])
    }

    @Test func heatAndLowPowerModeAreHeardOfUntilItIsLetGo() {
        final class Box: @unchecked Sendable { var got: [String] = [] }
        let center = NotificationCenter(), box = Box()
        var notices: PowerNotices? = PowerNotices(center: center) { kind, detail in box.got.append("\(kind) \(detail)") }
        center.post(name: ProcessInfo.thermalStateDidChangeNotification, object: nil)
        center.post(name: .NSProcessInfoPowerStateDidChange, object: nil)
        let info = ProcessInfo.processInfo
        let want = ["thermal \(PowerNotices.named(info.thermalState))", "low_power \(info.isLowPowerModeEnabled ? "on" : "off")"]
        #expect(notices != nil && box.got == want)
        notices = nil
        center.post(name: .NSProcessInfoPowerStateDidChange, object: nil)
        #expect(box.got == want)
        #expect([ProcessInfo.ThermalState.nominal, .fair, .serious, .critical].map(PowerNotices.named) == ["nominal", "fair", "serious", "critical"])
    }
}
}

extension AudioDaemon {
    func rawClientRestarting(_ yes: Bool) { rawRestarting = yes }
    func said(_ type: String, _ keys: [String]) -> [String] {
        outbox.items.map(\.json).filter { $0["type"] as? String == type }
            .map { e in keys.map { "\(e[$0] ?? "-")" }.joined(separator: " ") }
    }
}
