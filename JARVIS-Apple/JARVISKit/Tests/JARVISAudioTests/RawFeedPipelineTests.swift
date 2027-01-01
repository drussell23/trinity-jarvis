import AVFoundation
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
        var echoes: [EchoArrival] { box.all.compactMap { if case .echoArrival(let e) = $0 { return e }; return nil } }
        /// The fault of each report that has one.
        var faults: [RawFeedFault] { box.all.compactMap { if case .tapAlignment(let r) = $0 { return r.fault }; return nil } }
    }

    /// Turns of 1.2 s, one every 5 s from the second second on; the processed tap 20.5 ms behind the room.
    func feed(turns: Int, blips: [(start: Int64, end: Int64)] = [], transport: String = "built_in", measured: Bool = true, lead: Double = 0, expecting: [Double] = [], _ more: [String: String] = [:]) async throws -> Feed {
        let bursts = (0..<turns).map { k in (start: Int64(96_000 + k * 240_000), end: Int64(153_600 + k * 240_000)) }
        let h = try Harness(voice: WordsRoom(bursts: bursts + blips))
        h.q.sync { h.g.processedDelayFrames = 984 }
        h.render(seconds: lead)
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("rawfeed-\(UUID().uuidString)")
        let env = ["HOME": "/tmp", "JARVIS_AUDIOD_TURN_MAX_SILENCE_MS": "600", "JARVIS_AUDIOD_RUNTIME_DIR": dir.path,
                   "JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": "1000"].merging(more) { $1 }
        let ears = Ears(config: AudioDaemonConfig.load(environment: env), vad: EnergyVAD(), turn: FixedTurn(probability: 0.1),
                        stt: CountingTranscriber(), processed: h.g.processed.ring, raw: h.g.raw.ring, echo: MouthReference(mouth: h.mouth))
        if measured { await ears.configureRawFeed(route: "test-route", transport: transport, priorSeconds: 0.002, expecting: expecting) }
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
        let f = try await feed(turns: 1, ["JARVIS_AUDIOD_SYNC_TURN_WAIT_BASE_MS": "5000", "JARVIS_AUDIOD_SYNC_TURN_WAIT_HARD_CAP_MS": "9000"])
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
        let (delay, start) = await (f.ears.tapAlignment, f.ears.feed?.baselineMs)
        #expect(delay == 0 && start == nil)
        try await go(f, 5, reports: 4)                                             // begun before the new feed did: not all in it
        try await go(f, 5, reports: 5)
        #expect(abs((f.reports.last?.alignmentMs ?? 0) - -20.5) < 0.5 && f.faults.count == 1, "\(f.reports)")
    }

    /// Each report says by itself whether the feed is at fault, and which turn it is of.
    @Test func everyReportSaysWhetherTheFeedIsAtFault() async throws {
        let f = try await feed(turns: 0)
        for (lag, wrong) in [(-20.0, false), (3_000, true), (3_064, true), (-20, false), (100.5, true)] {
            #expect(await (f.ears.follow(lag) != nil) == wrong, "\(lag)")
        }
    }

    /// A place between two frames is that much later than the first.
    @Test func aPlaceBetweenTwoFramesIsKept() async throws {
        let f = try await feed(turns: 0)
        await drive(f.h, f.ears, seconds: 2)
        let at = try #require(f.h.g.raw.ring.hostTime(ofFrame: 48_000))
        await f.ears.probed(.init(frame: 48_000.5, psr: 99), of: .init(startHost: at, endHost: at, reference: []), from: 0,
                            epoch: f.ears.feedEpoch)
        #expect(abs(await f.ears.tapAlignment * 48_000 - 0.5) < 0.01)
        let none = Ears.RawProbe(startHost: at, endHost: at, reference: [])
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
        let late = Ears.RawProbe(startHost: HostClock.now, endHost: HostClock.now, reference: [])
        await drive(f.h, f.ears, seconds: 0.5)
        await f.ears.probed(RawFeedSearch.Found(frame: 0, psr: 99), of: late, from: 0, epoch: old)
        try await go(f, 0.5)
        #expect(await f.ears.tapAlignment == 0 && f.reports.isEmpty && f.faults.isEmpty)
    }

    /// While a turn is open, waiting for its audio or still to be found, it is not quiet; then it counts from the last sound.
    @Test func theQuietIsCountedFromTheLastSound() async throws {
        let f = try await feed(turns: 1)
        await drive(f.h, f.ears, seconds: 1)
        let early = await f.ears.quietSeconds() ?? -1
        #expect(abs(early - 1) < 0.15, "\(early)")                 // nothing heard since it began
        await drive(f.h, f.ears, seconds: 2)                                       // inside the turn (2.0 to 3.2 s)
        var (open, silent) = await (f.ears.speaking, f.ears.quietSeconds())
        #expect(open && silent == nil)
        for _ in 0..<60 where await f.ears.probe == nil { await drive(f.h, f.ears, seconds: 0.064) }
        let sought = await f.ears.probe != nil
        (open, silent) = await (f.ears.speaking, f.ears.quietSeconds())
        #expect(sought && !open && silent == nil)
        try await go(f, 1.5, reports: 1)
        let quiet = try #require(await f.ears.quietSeconds()), since = Double(f.h.g.currentFrame) / 48_000 - 3.2
        #expect(abs(quiet - since) < 0.3, "\(quiet) of \(since)")
        #expect(f.reports.count == 1)
    }

    /// A sound too short to be a turn is a sound.
    @Test func aBlipIsNotQuietEither() async throws {
        let f = try await feed(turns: 0, blips: [(144_000, 148_800)], ["JARVIS_AUDIOD_VAD_ONSET_WINDOWS": "3"])   // 100 ms at 3 s
        await drive(f.h, f.ears, seconds: 4)
        let quiet = try #require(await f.ears.quietSeconds())
        // Counted in the detector's windows (256 ms), to the end of the last one it touched.
        #expect(quiet > 0.3 && quiet < 0.95 && turnEvents(f.box) == [], "\(quiet)")
    }

    // MARK: the first turn after both clients were restarted

    /// Found in one search at either delay, and cut there; never by a guess.
    @Test(arguments: [(0.0, -20.5), (576, 555.5)]) func theFirstTurnIsCutWhereItIsFound(_ slip: Double, _ lag: Double) async throws {
        let f = try await feed(turns: 1, expecting: [-20.5, 555.4], ["JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": "4000"])
        f.slip(ms: slip)
        try await go(f, 5.5, reports: 1)
        #expect(turnEvents(f.box) == ["sample", "turn_end"])
        #expect(f.reports.count == 1 && abs(f.reports[0].alignmentMs - lag) < 0.5, "\(f.reports)")
        let cut = EnvelopeSearch.levels(try #require(samples(f.box).first).v.raw16k, hop: 160)
        let inStep = try await feed(turns: 1)
        try await go(inStep, 5.5)
        // (Without the pre-restart delay the same turn is cut some 20 ms off: the same words.)
        let same = EnvelopeSearch.levels(try #require(samples(inStep.box).first).v.raw16k, hop: 160)
        #expect(abs(cut.filter { $0 > -40 }.count - same.filter { $0 > -40 }.count) <= 4)
        #expect(await f.ears.expectedMs.isEmpty)
    }

    /// At neither: nothing is sent to be scored, and the wide search after the turn finds it for the next one.
    @Test func aTurnAtNeitherDelayIsNotCutByAGuess() async throws {
        let f = try await feed(turns: 2, expecting: [-20.5, 107.3], ["JARVIS_AUDIOD_RAW_FEED_SEARCH_MS": "1700"])
        f.slip(ms: 1_500)
        await drive(f.h, f.ears, seconds: 4.8)
        try await Task.sleep(nanoseconds: 50_000_000)
        #expect(turnEvents(f.box) == ["missing:slice_misaligned", "turn_end"])
        #expect(await f.ears.expectedMs == [-20.5, 107.3])
        try await go(f, 2, reports: 2)
        #expect(abs((f.reports.last?.alignmentMs ?? 0) - 1_479.5) < 0.5, "\(f.reports)")
        #expect(f.reports[0].turn == f.reports[1].turn && f.reports[0].turn > 0)     // one turn, looked for twice
        try await go(f, 6)
        #expect(turnEvents(f.box).suffix(2) == ["sample", "turn_end"])
    }

    /// Until the feed can hold the turn at the later delay, neither is ruled out.
    @Test func theFirstTurnWaitsForTheLaterDelay() async throws {
        let f = try await feed(turns: 1, expecting: [-20.5, 900])
        await drive(f.h, f.ears, seconds: 2.5)
        for _ in 0..<60 where await f.ears.pendingTurn == nil { await drive(f.h, f.ears, seconds: 0.064) }
        await drive(f.h, f.ears, seconds: 0.5)
        try await Task.sleep(nanoseconds: 50_000_000)
        let (open, silent) = await (f.ears.pendingTurn != nil, f.ears.quietSeconds())
        #expect(open && silent == nil)                                             // closed, and not handed on
        #expect(turnEvents(f.box) == [] && f.reports.isEmpty)
        #expect(await f.ears.delayInForce == 900)
        try await go(f, 1)
        #expect(turnEvents(f.box) == ["sample", "turn_end"])
    }

    // MARK: JARVIS's own voice in both feeds

    /// (The room's 12 ms; this rig plays a quantum, 10 ms, after its clock says, and its resampler takes 1.)
    /// A line played in the room: each feed's own delay of it, and nothing of the feed that has it cancelled.
    @Test(arguments: [(Float(0), 0.0), (0.4, 0), (0, 64)]) func aLinesEchoIsTimedInBothFeeds(_ residue: Float, _ slip: Double) async throws {
        let f = try await feed(turns: 0)
        f.h.q.sync { f.h.g.processedEchoGain = residue }
        if slip > 0 { f.slip(ms: slip) }
        let fmt = AVAudioFormat(standardFormatWithSampleRate: 16_000, channels: 1)!
        let said = OneAtATime.RawFeedTests.words(1.5, seed: 9), b = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 24_000)!
        b.frameLength = 24_000
        for i in said.indices { b.floatChannelData![0][i] = said[i] }
        try f.h.q.sync {
            let track = f.h.mouth.enqueue(requestId: "r", text: "")
            try f.h.mouth.add(format: fmt, to: track); f.h.mouth.add(buffer: b, to: track); f.h.mouth.finishRender(track)
        }
        await f.ears.probeEcho(from: f.h.host)
        await drive(f.h, f.ears, seconds: 3)
        for _ in 0..<300 where f.echoes.isEmpty { try await Task.sleep(nanoseconds: 10_000_000) }
        let e = try #require(f.echoes.first)
        #expect(abs((e.rawMs ?? -99) - (23 + slip)) < 0.5 && (e.rawPsr ?? 0) >= 20, "\(e)")
        if residue > 0 { #expect(abs((e.processedMs ?? -99) - 43.5) < 0.5, "\(e)") } else { #expect(e.processedMs == nil && e.processedPsr == nil) }
        #expect(f.echoes.count == 1)
    }

    /// One line at a time, and not before there is enough of it in both feeds.
    @Test func aLineIsLookedForOnceBothFeedsHoldIt() async throws {
        let f = try await feed(turns: 0)
        let first = f.h.host, later = HostClock.add(seconds: 0.3, to: first)
        await f.ears.probeEcho(from: first)
        await f.ears.probeEcho(from: later)
        await drive(f.h, f.ears, seconds: 0.5)
        #expect(await f.ears.echoFrom == first)
        await f.ears.put(echo: .init(startHost: first, endHost: f.h.host, reference: [1]))
        await f.ears.probeEcho(from: later)
        #expect(await f.ears.echoFrom == nil)
        for rawAhead in [true, false] {
            let g = try await feed(turns: 0)
            await g.ears.put(echo: .init(startHost: g.h.host, endHost: g.h.host, reference: [1]))
            let ring = rawAhead ? g.h.g.raw.ring : g.h.g.processed.ring
            g.h.q.sync {
                var host = g.h.host
                let zeros = [Float](repeating: 0, count: 480)
                for _ in 0..<200 { zeros.withUnsafeBufferPointer { ring.write($0.baseAddress!, count: 480, hostTime: host) }; host = HostClock.add(seconds: 0.01, to: host) }
            }
            await g.ears.lookForEcho()
            #expect(await g.ears.echoProbe != nil)
        }
        // A new raw feed: the old one's line is not in it.
        await f.ears.put(echo: .init(startHost: first, endHost: first, reference: [1]))
        await f.ears.replaceRaw(f.h.q.sync { f.h.g.restartRaw().ring })
        #expect(await f.ears.echoProbe == nil)
    }

    /// The raw client alone is restarted before the first turn: the delay outlives that, so both places still count.
    @Test func aNewRawClientLeavesTheExpectedDelays() async throws {
        let f = try await feed(turns: 0, expecting: [-20.5, 555.4])
        await f.ears.replaceRaw(f.h.q.sync { f.h.g.restartRaw().ring })
        #expect(await f.ears.expectedMs == [-20.5, 555.4])
    }

    @Test func silenceIsNotLookedFor() async throws {
        let f = try await feed(turns: 0)
        await f.ears.probeEcho(from: f.h.host)
        await drive(f.h, f.ears, seconds: 3)
        let (from, kept) = await (f.ears.echoFrom, f.ears.echoProbe != nil)
        #expect(f.echoes.isEmpty && from == nil && !kept)
        let unmeasured = try await feed(turns: 0, measured: false)
        await unmeasured.ears.probeEcho(from: unmeasured.h.host)
        #expect(await unmeasured.ears.echoFrom == nil)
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
            let f = try await feed(turns: 1, ["JARVIS_AUDIOD_SYNC_TURN_WAIT_HARD_CAP_MS": bound])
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

extension Ears {
    func put(echo p: RawProbe) { (echoFrom, echoProbe) = (nil, p) }
}
