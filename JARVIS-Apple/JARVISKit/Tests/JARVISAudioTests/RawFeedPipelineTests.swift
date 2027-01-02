import CoreAudio
import Foundation
import Testing
@testable import JARVISAudio
import JARVISLink

/// Turns of uneven words in the offline room, whose raw feed falls behind as
/// the operator's Mac's did (`OfflineGraph.slipRaw`).
extension OneAtATime.EarsTests {
    struct WordsRoom: RoomVoice {
        let bursts: [(start: Int64, end: Int64)]
        static let said = OneAtATime.RawFeedTests.words(30, seed: 21, rate: 48_000, room: 0)
        func fill(_ dst: UnsafeMutablePointer<Float>, frame: Int64, count: Int, rate: Double) {
            for i in 0..<count {
                let f = frame + Int64(i)
                let on = bursts.contains { f >= $0.start && f < $0.end }
                dst[i] = (on ? Self.said[Int(f) % Self.said.count] : 0) + 0.0003 * Float(sin(Double(f) * 1.7) * cos(Double(f) * 0.013))
            }
        }
    }

    final class Feed {
        let h: Harness, ears: Ears, box: Box, task: Task<Void, Never>, dir: URL
        init(h: Harness, ears: Ears, box: Box, task: Task<Void, Never>, dir: URL) {
            self.h = h; self.ears = ears; self.box = box; self.task = task; self.dir = dir
        }
        deinit { task.cancel(); try? FileManager.default.removeItem(at: dir) }
        func slip(ms: Double) { h.q.sync { h.g.slipRaw(frames: Int(ms * 48)) } }
        var reports: [TapAlignmentReport] { box.all.compactMap { if case .tapAlignment(let r) = $0 { return r }; return nil } }
        var faults: [RawFeedFault] { box.all.compactMap { if case .rawFeedFault(let f) = $0 { return f }; return nil } }
    }

    /// Turns of 1.2 s, one every 5 s from the second second on; the processed tap 20.5 ms behind the room.
    func feed(turns: Int, transport: String = "built_in", measured: Bool = true, lead: Double = 0, _ more: [String: String] = [:]) async throws -> Feed {
        let bursts = (0..<turns).map { k in (start: Int64(96_000 + k * 240_000), end: Int64(153_600 + k * 240_000)) }
        let h = try Harness(voice: WordsRoom(bursts: bursts))
        h.q.sync { h.g.processedDelayFrames = 984 }
        h.render(seconds: lead)
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("rawfeed-\(UUID().uuidString)")
        let env = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600", "JARVIS_AUDIOD_RUNTIME_DIR": dir.path,
                   "JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": "1000"].merging(more) { $1 }
        let ears = Ears(config: AudioDaemonConfig.load(environment: env), vad: EnergyVAD(), turn: FixedTurn(probability: 0.1),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        if measured { await ears.configureRawFeed(route: "test-route", transport: transport, priorSeconds: 0.002) }
        let (task, box) = collect(ears)
        return Feed(h: h, ears: ears, box: box, task: task, dir: dir)
    }

    /// Drive to `seconds` more, then let the off-actor search finish and be heard of.
    func go(_ f: Feed, _ seconds: Double, reports: Int? = nil) async throws {
        await drive(f.h, f.ears, seconds: seconds)
        for _ in 0..<500 where f.reports.count < (reports ?? 0) { try await Task.sleep(nanoseconds: 10_000_000) }
        await drive(f.h, f.ears, seconds: 0.13)
        try await Task.sleep(nanoseconds: 50_000_000)
    }

    /// (Searched from before the feed began, too: as much as there is.)
    @Test(arguments: [1.0, 2.5]) func theFirstTurnFindsTheFeedsDelayAndNothingIsWritten(_ search: Double) async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": String(search * 1000)])
        try await go(f, 5 + search, reports: 1)
        let r = try #require(f.reports.first)
        #expect(abs(r.alignmentMs - -20.5) < 0.5 && abs((r.residualMs ?? 0) - -20.5) < 0.5 && r.baselineMs == r.alignmentMs, "\(r)")
        #expect(r.route == "test-route" && r.priorMs == 2 && (r.psr ?? 99) >= 20)
        #expect(abs(await f.ears.tapAlignment * 1000 - r.alignmentMs) < 1e-6 && f.faults.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: f.dir.appendingPathComponent("tap_alignment.json").path))
    }

    /// Listening that starts with the rings already running finds it as well.
    @Test func aFeedJoinedPartWayIsFoundToo() async throws {
        let f = try await feed(turns: 1, lead: 1.5)
        try await go(f, 4.5, reports: 1)
        #expect(abs((f.reports.first?.alignmentMs ?? 0) - -20.5) < 0.5, "\(f.reports)")
    }

    /// A feed that has stopped is not waited for, however long the bound.
    @Test func aSilentFeedIsNotWaitedFor() async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_TURN_WAIT_TIMEOUT_MS": "5000"])
        await drive(f.h, f.ears, seconds: 2.5)
        f.h.q.sync { f.h.g.rawStalled = true }
        try await go(f, 2.5)
        #expect(turnEvents(f.box) == ["missing:raw_tap_behind", "turn_end"])
    }

    /// A file an older daemon left is not read.
    @Test func aSavedDelayIsIgnored() async throws {
        let f = try await feed(turns: 0)
        try FileManager.default.createDirectory(at: f.dir, withIntermediateDirectories: true)
        try Data(#"{"schema":"tap_alignment.1","routes":{"test-route":{"raw_minus_processed_ms":1193.8,"turns":3,"at":"x"}}}"#.utf8)
            .write(to: f.dir.appendingPathComponent("tap_alignment.json"))
        await f.ears.configureRawFeed(route: "test-route", transport: "usb", priorSeconds: 0)
        #expect(await f.ears.tapAlignment == 0)
    }

    /// One 64 ms step is followed, the second asks for a restart, and the new
    /// feed starts again from nothing.
    @Test func twoStepsAskForOneRestartAndTheNewFeedStartsAfresh() async throws {
        let f = try await feed(turns: 5, transport: "usb")
        try await go(f, 6, reports: 1)
        f.slip(ms: 64)
        try await go(f, 5, reports: 2)
        #expect(f.faults.isEmpty && abs((f.reports.last?.alignmentMs ?? 0) - 43.5) < 0.5, "\(f.reports)")
        #expect(abs((f.reports.last?.residualMs ?? 0) - 64) < 0.5)
        f.slip(ms: 64)
        try await go(f, 5, reports: 3)
        #expect(f.faults.count == 1 && f.faults.first?.reason == .drifted && abs((f.faults.first?.lagMs ?? 0) - 107.5) < 0.5, "\(f.faults)")
        await f.ears.replaceRaw(f.h.q.sync { f.h.g.restartRaw().ring })
        let (delay, start, wrong) = await (f.ears.tapAlignment, f.ears.feed?.baselineMs, f.ears.fault)
        #expect(delay == 0 && start == nil && wrong == nil)
        try await go(f, 5, reports: 4)                                             // begun before the new feed did: not all in it
        try await go(f, 5, reports: 5)
        #expect(abs((f.reports.last?.alignmentMs ?? 0) - -20.5) < 0.5 && f.faults.count == 1, "\(f.reports)")
    }

    /// Every turn measures it again; only a feed that recovered, or was
    /// restarted, has something new to say.
    @Test func aFaultIsToldOnceUntilTheFeedRecoversOrIsRestarted() async throws {
        let f = try await feed(turns: 0)
        for (lag, told) in [(3_000.0, 1), (3_064, 1), (-20, 1), (3_000, 2)] {
            await f.ears.follow(lag)
            try await go(f, 0.1)
            #expect(f.faults.count == told, "after \(lag)")
        }
        await f.ears.replaceRaw(f.h.q.sync { f.h.g.restartRaw().ring })
        await f.ears.follow(3_000)
        try await go(f, 0.1)
        #expect(f.faults.count == 3)
    }

    /// A place between two frames is that much later than the first.
    @Test func aPlaceBetweenTwoFramesIsKept() async throws {
        let f = try await feed(turns: 0)
        await drive(f.h, f.ears, seconds: 2)
        let at = try #require(f.h.g.raw.ring.hostTime(ofFrame: 48_000))
        await f.ears.probed(.init(frame: 48_000.5, psr: 99), of: .init(startHost: at, untilHost: at, reference: []), from: 0,
                            epoch: f.ears.feedEpoch)
        #expect(abs(await f.ears.tapAlignment * 48_000 - 0.5) < 0.01)
        let none = Ears.RawProbe(startHost: at, untilHost: at, reference: [])
        #expect(await !f.ears.probed(nil, of: none, from: 0, epoch: f.ears.feedEpoch))
    }

    /// Restarted with a turn still to be found in the old feed: what is found
    /// there says nothing of the new one.
    @Test func aSearchOfTheFeedBeforeARestartIsForgotten() async throws {
        let f = try await feed(turns: 1)
        for _ in 0..<100 where await f.ears.probe == nil { await drive(f.h, f.ears, seconds: 0.064) }
        let old = await f.ears.feedEpoch
        await f.ears.replaceRaw(f.h.q.sync { f.h.g.restartRaw().ring })
        #expect(await f.ears.probe == nil)
        let late = Ears.RawProbe(startHost: HostClock.now, untilHost: HostClock.now, reference: [])
        await drive(f.h, f.ears, seconds: 0.5)
        await f.ears.probed(RawFeedSearch.Found(frame: 0, psr: 99), of: late, from: 0, epoch: old)
        try await go(f, 0.5)
        #expect(await f.ears.tapAlignment == 0 && f.reports.isEmpty && f.faults.isEmpty)
    }

    /// Found out while the user is speaking: said when they have finished.
    @Test func aFaultFoundWhileSomeoneSpeaksWaitsForTheTurnToEnd() async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": "4000"])
        await drive(f.h, f.ears, seconds: 3.1)                                     // inside the turn
        #expect(await f.ears.speaking)
        await f.ears.follow(3_000)
        await drive(f.h, f.ears, seconds: 0.2)
        try await Task.sleep(nanoseconds: 50_000_000)
        #expect(f.faults.isEmpty)
        try await go(f, 2)
        #expect(f.faults.map(\.reason) == [.outOfBounds])
        await f.ears.askForRawFeedAgain()
        try await go(f, 0.1)
        #expect(f.faults.count == 2)                                              // asked again, still wrong
    }

    /// The cut holds the room; the speech is elsewhere in the ring, and is found and sent.
    @Test func aCutOfTheRoomIsLookedForAndSentAsTheSpeech() async throws {
        let f = try await feed(turns: 1, transport: "bluetooth", ["JARVIS_AUDIOD_TAP_ALIGNMENT_MS": "-950"])
        try await go(f, 4.5)
        #expect(turnEvents(f.box) == ["sample", "turn_end"])
        #expect(abs(await f.ears.tapAlignment * 1000 - -20.5) < 0.5)
        let levels = EnvelopeSearch.levels(try #require(samples(f.box).first).v.raw16k, hop: 160)
        #expect(levels.filter { $0 > -40 }.count > 40)                             // the words, not the room
    }

    /// Nowhere to be found: the turn goes on, and nothing is sent to be scored.
    @Test func aCutOfTheRoomThatCannotBeFoundIsNeverSent() async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_TAP_ALIGNMENT_MS": "-950", "JARVIS_AUDIOD_RAW_FEED_MIN_CORR_PSR": "1000"])
        try await go(f, 4.5)
        #expect(turnEvents(f.box) == ["missing:slice_misaligned", "turn_end"])
    }

    /// Found, cut again at the right place, and still not speech by the
    /// policy's bars: once is enough, and the cut is faint, not misaligned.
    @Test func aCutFoundAndStillFaintIsNotCalledMisaligned() async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_MIN_SNR_DB": "200"])
        try await go(f, 4.5)
        #expect(turnEvents(f.box) == ["missing:sample_faint", "turn_end"])
    }

    /// Loud enough, or enough of it: either is speech.
    @Test func aCutLoudEnoughIsSpeechHoweverLittleOfIt() async throws {
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_MIN_SPEECH_FRACTION": "2"])
        try await go(f, 4.5)
        #expect(turnEvents(f.box) == ["sample", "turn_end"])
    }

    /// Where no feed is measured (the offline room) nothing is judged by it.
    @Test func aFeedThatIsNotMeasuredIsNotJudged() async throws {
        let f = try await feed(turns: 1, measured: false)
        f.slip(ms: 2_500)
        try await go(f, 4.5)
        #expect(turnEvents(f.box) == ["sample", "turn_end"])
    }

    /// A feed known to be far behind: the turn waits its bound, and no longer.
    @Test func aTurnWaitsNoLongerThanItsBoundForTheRawFeed() async throws {
        for (bound, events) in [("300", ["missing:raw_wait_timeout", "turn_end"]), ("5000", ["sample", "turn_end"])] {
            let f = try await feed(turns: 1, ["JARVIS_AUDIOD_RAW_FEED_TURN_WAIT_TIMEOUT_MS": bound])
            f.slip(ms: 2_000)
            await f.ears.follow(1_979.5)
            await drive(f.h, f.ears, seconds: 5)
            try await Task.sleep(nanoseconds: 50_000_000)
            #expect(turnEvents(f.box) == (bound == "300" ? events : []), "\(bound): \(turnEvents(f.box))")
            try await go(f, 2)
            #expect(turnEvents(f.box) == events, "\(bound): \(turnEvents(f.box))")
        }
    }

    /// Lock-free and allocation-free: what the capture callback does, with its
    /// clock kept, asks the allocator for nothing.
    @Test func aDeliveryWithItsClockAllocatesNothing() throws {
        let ring = CaptureRing(seconds: 1, sampleRate: 48_000, maxCallbackFrames: 480)
        let sink = CaptureSink(ring: ring)
        let abl = AudioBufferList.allocate(maximumBuffers: 1)
        let audio = UnsafeMutablePointer<Float>.allocate(capacity: 480)
        audio.initialize(repeating: 0.1, count: 480)
        defer { free(abl.unsafeMutablePointer); audio.deallocate() }
        abl[0] = AudioBuffer(mNumberChannels: 1, mDataByteSize: 480 * 4, mData: audio)
        let list = UnsafePointer(abl.unsafeMutablePointer)
        let deliver = { (k: Int) in sink.ingest(list, frames: 480, hostTime: HostClock.now, sampleTime: Double(k * 480)) }
        deliver(0)                                                                  // whatever a first call sets up
        // (`while`: a debug build's `for` allocates on every pass, empty or not.)
        let quiet = try AllocationCount.during { var k = 1; while k <= 2_000 { deliver(k); k += 1 } }
        let loud = try AllocationCount.during { var k = 0; while k < 50 { free(malloc(64)); k += 1 } }
        #expect(quiet == 0 && loud == 50, "\(quiet) allocations in 2,000 deliveries; the counter saw \(loud) of 50")
        #expect(ring.deliveryClock.deliveries == 2_001 && ring.deliveryClock.missingFrames == 0)
    }
}

/// Allocations made by the calling thread, from the allocator's own hook.
enum AllocationCount {
    typealias Hook = @convention(c) (UInt32, UInt, UInt, UInt, UInt, UInt32) -> Void
    nonisolated(unsafe) static var count = 0
    nonisolated(unsafe) static var thread: pthread_t?

    static func during(_ body: () -> Void) throws -> Int {
        let found = try #require(dlsym(UnsafeMutableRawPointer(bitPattern: -2), "malloc_logger"))
        let hook = found.assumingMemoryBound(to: Hook?.self)
        let before = hook.pointee
        count = 0
        thread = pthread_self()
        // Bit 2: an allocation (malloc's stack logging types).
        hook.pointee = { type, _, _, _, _, _ in if type & 2 != 0, pthread_equal(pthread_self(), AllocationCount.thread) != 0 { AllocationCount.count += 1 } }
        body()
        hook.pointee = before
        return count
    }
}
